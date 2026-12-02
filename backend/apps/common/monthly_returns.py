"""Monthly cash-receipt returns with explicit, admin-reviewed accounting mappings."""
import csv
import hashlib
import io
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from apps.auditlog.models import AuditEvent
from apps.payments.models import Payment
from .models import MonthlyRevenueConfiguration
from .ui_api import FinanceRead

FORM=json.loads((Path(__file__).parent/'data'/'monthly_revenue_rows.json').read_text())
CODES={r['code'] for r in FORM['rows']}
CENT=Decimal('0.01')


def period(params):
    try:
        value=params.get('month',timezone.localdate().strftime('%Y-%m'))
        start=datetime.strptime(value,'%Y-%m').replace(tzinfo=ZoneInfo('Africa/Lagos'))
        if start.strftime('%Y-%m')!=value or not 2000<=start.year<=2100:raise ValueError
        end=start.replace(year=start.year+1,month=1) if start.month==12 else start.replace(month=start.month+1)
        return start,end
    except (TypeError,ValueError):raise ValidationError('Select a month in YYYY-MM format between 2000 and 2100.')


def cash(value):return format(value.quantize(CENT),'f')


def build_report(start,end,config):
    budgets=config.budgets if config else {};targets=config.targets.get(str(start.month),{}) if config else {};mappings=config.mappings if config else {}
    totals={code:[Decimal('0'),Decimal('0')] for code in CODES};sources={}
    separate={key:[Decimal('0'),Decimal('0')] for key in ['unallocated','deposits','collected']}
    qs=Payment.objects.filter(status='confirmed',currency='NGN',confirmed_at__gte=start.replace(month=1),confirmed_at__lt=end).select_related('invoice__department','recorded_context').prefetch_related('invoice__items').order_by('pk')
    for payment in qs.iterator(chunk_size=300):
        current=payment.confirmed_at>=start
        def add(bucket,amount):
            bucket[1]+=amount
            if current:bucket[0]+=amount
        add(separate['collected'],payment.amount)
        context=getattr(payment,'recorded_context',None)
        head=context.sub_head if context else ''
        if head=='deposit':add(separate['deposits'],payment.amount);continue
        items=list(payment.invoice.items.all());weights=[max(Decimal('0'),item.line_total) for item in items];base=sum(weights,Decimal('0'))
        if not base:add(separate['unallocated'],payment.amount);continue
        cents=int(payment.amount*100);numerators=[int(w*100)*cents for w in weights];denominator=int(base*100)
        shares=[n//denominator for n in numerators]
        for i in sorted(range(len(items)),key=lambda i:numerators[i]%denominator,reverse=True)[:cents-sum(shares)]:shares[i]+=1
        for item,share in zip(items,shares):
            amount=Decimal(share)/100
            identity=[str(payment.invoice.department_id),head,item.service_code]
            if item.service_code in {'MANUAL','OH-others'} or item.service_code.startswith(('DRF-','RF-rf_others_')):identity.append(item.description.casefold().strip())
            key=hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            source=sources.setdefault(key,{'key':key,'department':payment.invoice.department.name,'sub_head':head or 'unclassified','service':item.description,'service_code':item.service_code,'row_code':mappings.get(key,''),'amounts':[Decimal('0'),Decimal('0')]})
            add(source['amounts'],amount)
            add(totals[mappings[key]] if mappings.get(key) in CODES else separate['unallocated'],amount)
    rows=[{**row,'budget':budgets.get(row['code']),'monthly_target':targets.get(row['code']),'monthly_actual':cash(totals[row['code']][0]),'cumulative':cash(totals[row['code']][1])} for row in FORM['rows']]
    def sum_rows(part):
        return {field:cash(sum((Decimal(row[field]) for row in part if row[field] is not None),Decimal('0'))) if any(row[field] is not None for row in part) else None for field in ['budget','monthly_target','monthly_actual','cumulative']}
    sections=[{'rows':rows[:46],'subtotal':sum_rows(rows[:46])},{'rows':rows[46:],'subtotal':sum_rows(rows[46:])}]
    for source in sources.values():source['monthly_actual'],source['cumulative']=map(cash,source.pop('amounts'))
    return {**FORM,'month':start.strftime('%Y-%m'),'month_label':start.strftime('%B %Y'),'year':start.year,'revision':config.revision if config else 0,'rows':rows,'sections':sections,'totals':sum_rows(rows),'sources':sorted(sources.values(),key=lambda s:(s['department'],s['service'])),'reconciliation':{key:{'monthly_actual':cash(values[0]),'cumulative':cash(values[1])} for key,values in separate.items()},'note':'Confirmed NGN receipts by confirmation date. Cumulative is January through the selected month. Only admin-mapped services enter numbered revenue rows. Figures are gross cash receipts; partial refund amounts are not netted. Deposits remain separate and are not applied to service revenue. Annual budgets and monthly targets are entered independently; blank means not set. Mappings apply to the selected reporting year; changes recalculate that year. These are cash receipts, not bank settlement or accrual accounts.'}


class MonthlyReturnsView(APIView):
    permission_classes=[FinanceRead]
    def get(self,request):
        start,end=period(request.query_params)
        config=MonthlyRevenueConfiguration.objects.filter(year=start.year).first()
        data=build_report(start,end,config);data['can_edit']=request.user.role=='super_admin'
        if request.query_params.get('export')=='print':
            response=render(request,'paypoint/monthly_returns.html',data)
        elif request.query_params.get('export')=='csv':
            stream=io.StringIO();writer=csv.writer(stream);writer.writerow([FORM['title'],data['month_label']]);writer.writerow(['Sub-head','Details','Annual budget (NGN)','Monthly target (NGN)','Monthly actual (NGN)','Cumulative (NGN)'])
            for section in data['sections']:
                for row in section['rows']:writer.writerow([row['code'],row['details'],row['budget'],row['monthly_target'],row['monthly_actual'],row['cumulative']])
                writer.writerow(['','SUB-TOTAL',*section['subtotal'].values()])
            writer.writerow(['','GRAND TOTAL',*data['totals'].values()])
            for key,values in data['reconciliation'].items():writer.writerow(['',key,'','',values['monthly_actual'],values['cumulative']])
            writer.writerow([data['note']]);response=HttpResponse('\ufeff'+stream.getvalue(),content_type='text/csv; charset=utf-8');response['Content-Disposition']=f'attachment; filename="monthly-returns-{data["month"]}.csv"'
        else:response=Response(data)
        response['Cache-Control']='no-store';return response

    @transaction.atomic
    def post(self,request):
        if not isinstance(request.data,dict):raise ValidationError('Submit a report setup object.')
        if request.user.role!='super_admin':raise PermissionDenied('Only an administrator can set budgets, targets or accounting mappings.')
        start,end=period(request.query_params)
        config,_=MonthlyRevenueConfiguration.objects.get_or_create(year=start.year)
        config=MonthlyRevenueConfiguration.objects.select_for_update().get(pk=config.pk)
        if request.data.get('revision')!=config.revision:raise ValidationError('This report setup changed. Reload it before saving.')
        def amounts(raw):
            if not isinstance(raw,dict) or set(raw)-CODES:raise ValidationError('Unknown revenue row.')
            result={}
            for key,value in raw.items():
                if value is None or value=='':continue
                try:
                    number=Decimal(str(value))
                    if not number.is_finite() or number<0 or number>Decimal('99999999999999999.99') or number.as_tuple().exponent < -2:raise InvalidOperation
                except (InvalidOperation,ValueError):raise ValidationError('Amounts must be non-negative NGN values with at most two decimal places.')
                result[key]=cash(number)
            return result
        budgets=amounts(request.data.get('budgets',{}));targets=amounts(request.data.get('targets',{}))
        mappings=request.data.get('mappings',{})
        known={s['key'] for s in build_report(start,end,config)['sources']}
        if not isinstance(mappings,dict) or len(mappings)>10000 or any(key not in known or not isinstance(code,str) or code and code not in CODES for key,code in mappings.items()):raise ValidationError('Select valid source services and revenue rows.')
        before={'budgets':config.budgets,'targets':config.targets,'mappings':config.mappings,'revision':config.revision}
        config.budgets=budgets;config.targets={**config.targets,str(start.month):targets}
        config.mappings={**config.mappings,**mappings};config.revision+=1;config.save()
        AuditEvent.record('report.monthly_returns_setup',actor=request.user,obj=config,request=request,metadata={'year':start.year,'month':start.month,'before':before,'after':{'budgets':config.budgets,'targets':config.targets,'mappings':config.mappings,'revision':config.revision}})
        return Response({'detail':'Monthly returns setup saved.','revision':config.revision})

from drf_spectacular.utils import extend_schema_view, extend_schema, OpenApiTypes
extend_schema_view(get=extend_schema(operation_id='monthly_revenue_returns',responses=OpenApiTypes.OBJECT),post=extend_schema(operation_id='configure_monthly_revenue_returns',request=OpenApiTypes.OBJECT,responses=OpenApiTypes.OBJECT))(MonthlyReturnsView)
