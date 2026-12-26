"""Discharge charges and a locked, single-spend deposit credit ledger."""
import hashlib
import json
import secrets
from decimal import Decimal
from django.db import transaction,connection
from django.db.models import Sum,Q
from django.shortcuts import get_object_or_404,render
from django.utils import timezone
from rest_framework import serializers,permissions
from rest_framework.exceptions import ValidationError,PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from apps.billing.models import Invoice,InvoiceItem
from apps.payments.models import Payment,Receipt
from apps.payments.slip_reference import validate_slip_reference
from django.core.exceptions import ValidationError as DjangoValidationError
from apps.auditlog.models import AuditEvent
from .models import DischargeSettlement,RecordedPayment,CashPoint,Sequence,Alert
from .record_payment import verified_deposit
from .revenue_api import scoped_cash_points,scoped
from .overhead import OverheadSelection,price_basket
from .drf import DRFSelection,price_drf
from .rf import department_catalogue

class DischargeInput(serializers.Serializer):
    action=serializers.ChoiceField(choices=['quote','confirm'],default='quote')
    patient_name=serializers.CharField(max_length=200)
    department=serializers.UUIDField()
    cash_point=serializers.UUIDField()
    patient_type=serializers.ChoiceField(choices=['regular','nhis','imshia'],default='regular')
    overhead_items=OverheadSelection(many=True,default=list,max_length=100)
    rf_department=serializers.CharField(max_length=100,allow_blank=True,default='')
    rf_items=OverheadSelection(many=True,default=list,max_length=250)
    drf_items=DRFSelection(many=True,default=list,max_length=322)
    deposit_reference=serializers.CharField(max_length=120,allow_blank=True,default='')
    channel=serializers.ChoiceField(choices=['cash','pos','bank_transfer'],default='cash')
    submitted_reference=serializers.CharField(max_length=120,allow_blank=True,default='')
    payment_received=serializers.BooleanField(default=False)
    idempotency_key=serializers.UUIDField()
    quoted_total=serializers.DecimalField(max_digits=19,decimal_places=2,required=False)
    quoted_balance=serializers.DecimalField(max_digits=19,decimal_places=2,required=False)

@transaction.atomic
def delete_discharge(request,settlement_id):
    if request.user.role!='super_admin':raise PermissionDenied('Only a Super Administrator may delete a discharge.')
    reason=serializers.CharField(min_length=5,max_length=255).run_validation(request.data.get('reason'))
    obj=get_object_or_404(DischargeSettlement,pk=settlement_id)
    CashPoint.objects.select_for_update().get(pk=obj.cash_point_id)
    if obj.deposit_receipt_id:Payment.objects.select_for_update().get(pk=obj.deposit_receipt.payment_id)
    obj=DischargeSettlement.objects.select_for_update(of=('self',)).select_related('invoice','payment','deposit_receipt').get(pk=obj.pk)
    if obj.deleted_at:return
    from .models import ServiceDelivery
    from apps.operations.models import ReconciliationItem
    if ServiceDelivery.objects.filter(item__invoice=obj.invoice).exists():raise ValidationError('Services have been delivered. Finance review is required before cancelling this discharge.')
    if obj.payment_id:
        payment=Payment.objects.select_for_update().get(pk=obj.payment_id)
        if payment.refunds.exists() or payment.reversals.exists() or ReconciliationItem.objects.filter(payment=payment).exists():raise ValidationError('This discharge has refund, reversal or reconciliation records. Resolve them through finance before deletion.')
        payment.status='reversed';payment.save(update_fields=['status','updated_at'])
    obj.invoice.status='cancelled';obj.invoice.amount_paid=0;obj.invoice.save(update_fields=['status','amount_paid','updated_at'])
    obj.deleted_at=timezone.now();obj.deleted_by=request.user;obj.delete_reason=reason;obj.save(update_fields=['deleted_at','deleted_by','delete_reason','updated_at'])
    AuditEvent.record('payment.discharge_deleted',actor=request.user,obj=obj,request=request,reason=reason,metadata={'snapshot':obj.snapshot,'payment_id':str(obj.payment_id) if obj.payment_id else None,'deposit_receipt_id':str(obj.deposit_receipt_id) if obj.deposit_receipt_id else None,'deposit_credit_restored':str(obj.deposit_applied),'note':'Record cancelled, no funds refunded; original deposit and historical documents retained.'})


class DischargeView(APIView):
    permission_classes=[permissions.IsAuthenticated]
    def get(self,request):
        qs=DischargeSettlement.objects.filter(deleted_at__isnull=True).select_related('invoice__department','cash_point','created_by','deposit_receipt','payment')
        if request.user.role not in {'super_admin','finance','management','auditor'}:qs=qs.filter(created_by=request.user)
        if not request.query_params.get('id'):
            from rest_framework.pagination import PageNumberPagination
            from .revenue_api import dated
            qs=dated(qs,request.query_params)
            search=request.query_params.get('search','').strip()
            if search:qs=qs.filter(Q(invoice__patient_name__icontains=search)|Q(invoice__invoice_number__icontains=search)|Q(deposit_receipt__receipt_number__icontains=search))
            paginator=PageNumberPagination();paginator.page_size=25;paginator.page_size_query_param='page_size';paginator.max_page_size=100
            page=paginator.paginate_queryset(qs.order_by('-created_at','pk'),request)
            response=paginator.get_paginated_response([{'id':str(row.pk),'reference':row.invoice.invoice_number,'patient_name':row.invoice.patient_display_name,'department':row.invoice.department.name,'total':row.snapshot['total'],'status':row.payment.status if row.payment_id else 'deposit_covered','deposit_applied':row.deposit_applied,'amount':row.snapshot['balance'],'created_at':row.created_at,'payment_id':str(row.payment_id) if row.payment_id else None,'print_url':'payments/discharges/?id='+str(row.pk)} for row in page]);response['Cache-Control']='no-store';return response
        obj=get_object_or_404(qs,pk=serializers.UUIDField().run_validation(request.query_params.get('id')))
        from apps.payments.receipt_assets import logo_data_uri
        import qrcode,base64
        from io import BytesIO
        from django.conf import settings
        image=BytesIO();qrcode.make(getattr(settings,'PAYPOINT_PUBLIC_ORIGIN','https://www.imsuth.site').rstrip('/')+'/paypoint/api/v1/record-payment/discharge/?id='+str(obj.pk)).save(image,format='PNG')
        AuditEvent.record('payment.discharge_statement_viewed',actor=request.user,obj=obj,request=request)
        response=render(request,'paypoint/discharge.html',{'settlement':obj,'data':obj.snapshot,'items':obj.invoice.items.all(),'logo':logo_data_uri(),'qr':'data:image/png;base64,'+base64.b64encode(image.getvalue()).decode()});response['Cache-Control']='no-store';return response
    def delete(self,request):
        delete_discharge(request,serializers.UUIDField().run_validation(request.query_params.get('id')))
        return Response(status=204)
    @transaction.atomic
    def post(self,request):
        if request.user.role not in {'super_admin','finance','cashier'}:raise PermissionDenied()
        serializer=DischargeInput(data=request.data);serializer.is_valid(raise_exception=True);data=serializer.validated_data
        if connection.vendor=='postgresql':
            with connection.cursor() as cursor:cursor.execute('SELECT pg_advisory_xact_lock(%s)',[int(hashlib.sha256(str(data['idempotency_key']).encode()).hexdigest()[:15],16)])
        point=scoped_cash_points(CashPoint.objects.select_for_update().filter(is_active=True),request.user).filter(pk=data['cash_point']).first()
        if not point:raise ValidationError('Select an active permitted cash point.')
        digest={k:v for k,v in data.items() if k not in {'action','quoted_total','quoted_balance'}}
        fingerprint=hashlib.sha256(json.dumps(digest,default=str,sort_keys=True).encode()).hexdigest()
        existing=DischargeSettlement.objects.filter(idempotency_key=data['idempotency_key']).first()
        if existing:
            if existing.deleted_at:raise ValidationError('This discharge was deleted. Start a new discharge instead of retrying the old request.')
            if existing.created_by_id!=request.user.pk or existing.fingerprint!=fingerprint:raise ValidationError('Request key already used. Start a new discharge for changed charges.')
            return Response({'settlement_id':str(existing.pk),'receipt_id':str(existing.payment.receipt.pk) if existing.payment_id else None,'snapshot':existing.snapshot,'print_url':'record-payment/discharge/?id='+str(existing.pk)})
        from apps.catalogue.models import Department
        departments=Department.objects.filter(pk=data['department'],is_active=True)
        if not(request.user.role=='cashier' and point.department_id is None):departments=scoped(departments,request.user,'pk')
        department=departments.first()
        if not department:raise ValidationError('Select an active permitted department.')
        baskets=[]
        if data['overhead_items']:baskets.append(('OH',price_basket(data['overhead_items'],data['patient_type'])))
        if data['rf_items']:
            catalogue=department_catalogue(data['rf_department'])
            if not catalogue:raise ValidationError('Select an R/F department.')
            baskets.append(('RF',price_basket(data['rf_items'],data['patient_type'],catalogue)))
        if data['drf_items']:baskets.append(('DRF',price_drf(data['drf_items'],data['patient_type'])))
        if not baskets:raise ValidationError('Add at least one Over-head, R/F or DRF charge.')
        total=sum((Decimal(b['net_total']) for _,b in baskets),Decimal('0'))
        if total<=0 or total>Decimal('99999999999999999.99'):raise ValidationError('The discharge total is outside the allowed amount range.')
        deposit=None;available=Decimal('0')
        if data['deposit_reference']:
            deposit=verified_deposit(request,data['deposit_reference'])
            locked=Payment.objects.select_for_update().get(pk=deposit.payment_id)
            if locked.status!='confirmed' or locked.refunds.exists() or locked.reversals.exists():raise ValidationError('The deposit has a refund or reversal history and needs finance review.')
            if ' '.join(deposit.invoice.patient_display_name.casefold().split())!=' '.join(data['patient_name'].casefold().split()):raise ValidationError('Patient name must match the deposit receipt. Check the name before continuing.')
            used=DischargeSettlement.objects.filter(deposit_receipt=deposit,deleted_at__isnull=True).aggregate(n=Sum('deposit_applied'))['n'] or Decimal('0')
            available=max(Decimal('0'),deposit.amount-used)
            if available<=0:raise ValidationError('This deposit has already been fully applied.')
        applied=min(total,available);balance=total-applied
        snapshot={'patient_name':data['patient_name'],'patient_type':data['patient_type'],'total':str(total),'deposit_reference':deposit.receipt_number if deposit else '', 'deposit_original':str(deposit.amount if deposit else 0),'deposit_available':str(available),'deposit_applied':str(applied),'deposit_remaining':str(available-applied),'balance':str(balance),'baskets':[{'head':head,**basket} for head,basket in baskets]}
        if data['action']=='quote':return Response(snapshot)
        if data.get('quoted_total')!=total or data.get('quoted_balance')!=balance:raise ValidationError('Charges or deposit balance changed. Review a fresh quote before confirming.')
        reference=''
        if balance:
            if not data['payment_received']:raise ValidationError('Confirm receipt of the remaining balance.')
            if data['channel']!='cash':
                try:reference=validate_slip_reference(data['submitted_reference'],data['channel'],compact=True)
                except DjangoValidationError as error:raise ValidationError(error.messages)
                references=Q(submitted_reference__iexact=reference)|Q(provider_reference__iexact=reference)
                if data['channel']=='bank_transfer':
                    first,last=reference.split('/')
                    references|=Q(submitted_reference__istartswith=first,submitted_reference__iendswith=last)
                if Payment.objects.filter(references,channel=data['channel']).exclude(dischargesettlement__deleted_at__isnull=False).exists():raise ValidationError('This payment reference is already recorded.')
            if data['channel']=='cash' and point.daily_limit is not None:
                used=RecordedPayment.objects.filter(cash_point=point,payment__channel='cash',created_at__date=timezone.localdate()).exclude(payment__status__in=['failed','expired','refunded','reversed']).aggregate(n=Sum('entered_total'))['n'] or Decimal('0')
                if used+balance>point.daily_limit:raise ValidationError('Cash point daily limit would be exceeded.')
        year=timezone.localdate().year
        invoice=Invoice.objects.create(invoice_number=f'INV-{year}-{Sequence.next_value(f"invoice:{year}"):08d}',payment_reference=f'PAY-{year}-{Sequence.next_value(f"payment-reference:{year}"):010d}',patient_name=data['patient_name'],department=department,created_by=request.user,total_amount=total,amount_paid=applied,currency='NGN',status='partially_paid' if balance else 'paid',idempotency_key='discharge:'+str(data['idempotency_key']))
        for head,basket in baskets:
            for row in basket['items']:
                InvoiceItem.objects.create(invoice=invoice,is_manual=True,service_code=(head+'-'+row['code'])[:32],description=row['description'][:200],quantity=1,unit_amount=Decimal(row['net_amount']),currency='NGN')
        payment=None
        if balance:
            payment=Payment.create_intent(invoice=invoice,channel=data['channel'],initiated_by=request.user,idempotency_key='discharge:'+str(data['idempotency_key']))
            payment.status='confirmed';payment.confirmed_at=timezone.now();payment.submitted_reference=reference;payment.cash_receiver=(request.user.get_full_name().strip() or request.user.username) if data['channel']=='cash' else '';payment.save()
            invoice.status='paid';invoice.amount_paid=total;invoice.save()
            Receipt.objects.create(payment=payment,invoice=invoice,receipt_number=f'IMSUTH-RCT-{year}-{Sequence.next_value(f"receipt:{year}"):010d}',verification_token=secrets.token_hex(32),amount=balance,currency='NGN')
            RecordedPayment.objects.create(payment=payment,created_by=request.user,cash_point=point,idempotency_key='discharge:'+str(data['idempotency_key']),fingerprint=fingerprint,sub_head='discharge',approved_total=balance,entered_total=balance,patient_type=data['patient_type'],base_total=sum((Decimal(basket['base_total']) for _,basket in baskets),Decimal('0')),discount_total=sum((Decimal(basket['discount_total']) for _,basket in baskets),Decimal('0')),deposit_receipt=deposit)
        obj=DischargeSettlement.objects.create(idempotency_key=data['idempotency_key'],fingerprint=fingerprint,created_by=request.user,cash_point=point,invoice=invoice,payment=payment,deposit_receipt=deposit,deposit_applied=applied,snapshot=snapshot)
        if any(row.get('kind')=='editable' for _,basket in baskets for row in basket['items']):
            Alert.objects.create(department=department,alert_type='service_price_change',severity='medium',description='Discharge contains officer-entered service or drug prices; review the discharge statement.',related_type='common.DischargeSettlement',related_id=str(obj.pk))
        AuditEvent.record('payment.discharge_settled',actor=request.user,obj=obj,request=request,metadata=snapshot)
        return Response({'settlement_id':str(obj.pk),'receipt_id':str(payment.receipt.pk) if payment else None,'snapshot':snapshot,'print_url':'record-payment/discharge/?id='+str(obj.pk)},status=201)

from drf_spectacular.utils import extend_schema_view,extend_schema,OpenApiTypes
extend_schema_view(get=extend_schema(operation_id='print_discharge_settlement',responses=OpenApiTypes.OBJECT),post=extend_schema(operation_id='quote_or_confirm_discharge',request=DischargeInput,responses=OpenApiTypes.OBJECT))(DischargeView)

class DischargeDirectoryView(DischargeView):
    http_method_names=['get','delete','head','options']

extend_schema_view(delete=extend_schema(operation_id='delete_discharge_settlement',request=OpenApiTypes.OBJECT,responses={204:None}))(DischargeView)
extend_schema_view(get=extend_schema(operation_id='discharge_transaction_directory',responses=OpenApiTypes.OBJECT),delete=extend_schema(operation_id='delete_discharge_transaction',request=OpenApiTypes.OBJECT,responses={204:None}))(DischargeDirectoryView)
