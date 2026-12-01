from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo
from uuid import uuid4
from django.test import TestCase
from rest_framework.test import APIClient
from apps.accounts.models import User
from apps.billing.models import Invoice,InvoiceItem
from apps.payments.models import Payment
from .models import RecordedPayment,MonthlyRevenueConfiguration
from . import test_revenue_api
from .monthly_returns import FORM

class MonthlyReturnsTests(TestCase):
    @classmethod
    def setUpTestData(cls):test_revenue_api.RevenueControlTests.setUpTestData.__func__(cls)
    def setUp(self):
        self.client=APIClient();self.client.force_authenticate(self.admin)
        Payment.objects.update(status='pending')
        self.invoice2=Invoice.objects.create(patient=self.patient,department=self.dep,created_by=self.cashier,total_amount=400,status='paid',amount_paid=400)
        InvoiceItem.objects.create(invoice=self.invoice2,is_manual=True,service_code='OH-first',description='First service',quantity=1,unit_amount=100)
        InvoiceItem.objects.create(invoice=self.invoice2,is_manual=True,service_code='OH-second',description='Second service',quantity=1,unit_amount=300)
        self.make(100,1);self.make(200,2);self.make(50,2,head='deposit')
        self.make(999,2,status='pending');self.make(999,3)
    def make(self,amount,month,head='overhead',status='confirmed'):
        token=str(uuid4())
        payment=Payment.objects.create(invoice=self.invoice2,reference=token,idempotency_key=token,amount=amount,channel='cash',currency='NGN',status=status,confirmed_at=datetime(2026,month,15,12,tzinfo=ZoneInfo('Africa/Lagos')),initiated_by=self.cashier)
        RecordedPayment.objects.create(payment=payment,cash_point=self.point,created_by=self.cashier,idempotency_key=token,fingerprint='test',sub_head=head,approved_total=400,entered_total=amount)
        return payment
    def get(self,**kwargs):return self.client.get('/api/v1/reports/monthly-returns/',{'month':'2026-02',**kwargs})
    def save(self,**kwargs):
        initial={'revision':0,'budgets':{'1010':'10000.00'},'targets':{'1010':'750.00'},'mappings':{}}
        return self.client.post('/api/v1/reports/monthly-returns/?month=2026-02',{**initial,**kwargs},format='json')
    def test_exact_form_rows_and_unallocated_deposits_reconcile(self):
        data=self.get().data
        self.assertEqual(len(data['rows']),79)
        self.assertEqual(data['rows'][0]['code'],'1010');self.assertEqual(data['rows'][-1]['code'],'1091')
        self.assertEqual(data['reconciliation']['unallocated'],{'monthly_actual':'200.00','cumulative':'300.00'})
        self.assertEqual(data['reconciliation']['deposits'],{'monthly_actual':'50.00','cumulative':'50.00'})
        self.assertEqual(data['reconciliation']['collected'],{'monthly_actual':'250.00','cumulative':'350.00'})
        self.assertEqual(data['totals']['monthly_actual'],'0.00');self.assertIsNone(data['rows'][0]['budget'])
        self.assertEqual(data['sources'][0]['monthly_actual'],'50.00')
    def test_reviewed_mapping_budget_targets_and_stale_revision(self):
        source=self.get().data['sources'][0]
        response=self.save(mappings={source['key']:'1010'});self.assertEqual(response.status_code,200,response.data)
        data=self.get().data;row=data['rows'][0]
        self.assertEqual((row['budget'],row['monthly_target'],row['monthly_actual'],row['cumulative']),('10000.00','750.00','50.00','75.00'))
        self.assertEqual(data['reconciliation']['unallocated']['monthly_actual'],'150.00')
        self.assertEqual(self.save().status_code,400)
        self.assertEqual(MonthlyRevenueConfiguration.objects.get().revision,1)
        for month in ['2026-01','2026-03']:
            other=self.client.get('/api/v1/reports/monthly-returns/',{'month':month}).data
            self.assertIsNone(other['rows'][0]['monthly_target']);self.assertEqual(other['rows'][0]['budget'],'10000.00')
    def test_invalid_plans_and_mappings_never_saved(self):
        for change in [{'budgets':{'bad':'5'}},{'budgets':{'1010':'-1'}},{'budgets':{'1010':'NaN'}},{'targets':{'1010':'1.001'}},{'mappings':{'unknown':'1010'}},{'mappings':{self.get().data['sources'][0]['key']:'9999'}}]:
            with self.subTest(change=change):self.assertEqual(self.save(**change).status_code,400)
        self.assertEqual(MonthlyRevenueConfiguration.objects.count(),0)
        for month in ['bad','2026-13','2026-2','1999-01']:self.assertEqual(self.get(month=month).status_code,400)
    def test_print_and_csv_cover_both_sections(self):
        response=self.get(export='print');self.assertEqual(response.status_code,200)
        self.assertContains(response,'MONTHLY RETURNS ON REVENUE');self.assertContains(response,'MAMMOGRAM');self.assertContains(response,'GRAND TOTAL');self.assertContains(response,'SIGNATURE / DATE');self.assertIn('no-store',response['Cache-Control'])
        response=self.get(export='csv');self.assertEqual(response.status_code,200);self.assertIn('MAMMOGRAM',response.content.decode());self.assertIn('350.00',response.content.decode())
    def test_access_admin_edits_auditor_reads_cashier_denied(self):
        auditor=User.objects.create_user(username='monthly-audit',role='auditor',page_access=['reports-monthly-returns'])
        self.client.force_authenticate(user=None);self.client.force_login(auditor)
        self.assertEqual(self.get().status_code,200);self.assertEqual(self.save().status_code,403)
        self.client.logout();self.client.force_login(self.cashier)
        self.assertEqual(self.get().status_code,403)
        self.client.logout();self.assertIn(self.get().status_code,[401,403])
    def test_cent_allocation_does_not_round_up_total(self):
        Payment.objects.update(status='pending')
        self.make(Decimal('0.03'),2)
        data=self.get().data
        self.assertEqual(sum((Decimal(s['monthly_actual']) for s in data['sources']),Decimal('0')),Decimal('0.03'))
