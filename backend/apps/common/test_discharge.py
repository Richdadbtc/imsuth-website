from decimal import Decimal
from uuid import uuid4
from django.test import TestCase
from rest_framework.test import APIClient
from apps.payments.models import Payment,Receipt
from apps.operations.services import request_refund,request_reversal
from django.core.exceptions import ValidationError as DjangoValidationError
from .models import RecordedPayment,DischargeSettlement
from . import test_revenue_api

class DischargeTests(TestCase):
    @classmethod
    def setUpTestData(cls):test_revenue_api.RevenueControlTests.setUpTestData.__func__(cls)
    def setUp(self):
        self.client=APIClient();self.client.force_authenticate(self.cashier)
        self.point.daily_limit=None;self.point.save()
        self.payment.amount=1000;self.payment.save();Receipt.objects.filter(pk=self.receipt.pk).update(amount=1000);self.receipt.refresh_from_db()
        RecordedPayment.objects.create(payment=self.payment,cash_point=self.point,created_by=self.cashier,idempotency_key='deposit-fixture',fingerprint='test',sub_head='deposit',approved_total=1000,entered_total=1000)
        self.data={'action':'quote','idempotency_key':str(uuid4()),'patient_name':self.invoice.patient_display_name,'department':str(self.dep.pk),'cash_point':str(self.point.pk),'overhead_items':[{'code':'consultation','quantity':1}],'drf_items':[{'name':'Test drug','quantity':1,'unit_amount':'500'}],'deposit_reference':self.receipt.receipt_number,'channel':'cash','payment_received':True}
    def post(self):return self.client.post('/api/v1/record-payment/discharge/',self.data,format='json')
    def confirm(self):
        quote=self.post();self.assertEqual(quote.status_code,200,quote.data)
        self.data.update(action='confirm',quoted_total=quote.data['total'],quoted_balance=quote.data['balance'])
        return self.post()
    def test_combined_charges_credit_new_receipt_and_idempotency(self):
        result=self.confirm();self.assertEqual(result.status_code,201,result.data)
        obj=DischargeSettlement.objects.get();self.assertEqual(obj.deposit_applied,1000)
        self.assertEqual(obj.invoice.total_amount,1500);self.assertEqual(obj.invoice.amount_paid,1500)
        self.assertEqual(obj.payment.amount,500);self.assertEqual(obj.payment.receipt.amount,500)
        self.assertEqual(obj.payment.recorded_context.sub_head,'discharge')
        retry=self.post();self.assertEqual(retry.status_code,200);self.assertEqual(retry.data['settlement_id'],str(obj.pk))
        self.assertEqual(DischargeSettlement.objects.count(),1);self.assertEqual(Payment.objects.count(),2)
        printed=self.client.get('/api/v1/'+result.data['print_url']);self.assertContains(printed,'New money received at discharge')
        official=self.client.get(f'/api/v1/receipts/{obj.payment.receipt.pk}/print/');self.assertContains(official,'Discharge settlement')
    def test_deposit_can_never_be_spent_twice_and_zero_balance_does_not_make_payment(self):
        self.data['drf_items']=[]
        first=self.confirm();self.assertEqual(first.status_code,201,first.data)
        self.assertIsNone(DischargeSettlement.objects.get().payment_id)
        self.assertEqual(Payment.objects.count(),1);self.assertEqual(Receipt.objects.count(),1)
        self.data.update(action='quote',idempotency_key=str(uuid4()))
        self.assertEqual(self.post().status_code,400)
        with self.assertRaises(DjangoValidationError):request_refund(payment=self.payment,amount=100,reason='test',requested_by=self.cashier)
        with self.assertRaises(DjangoValidationError):request_reversal(payment=self.payment,reason='test',requested_by=self.cashier)
    def test_excess_deposit_is_retained_and_old_quote_cannot_overspend(self):
        self.data['drf_items']=[];self.data['overhead_items']=[{'code':'report_local','quantity':1}]
        self.data['overhead_items']=[{'code':'others','quantity':1,'unit_amount':'400','description':'Custom charge'}]
        result=self.confirm();self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(Decimal(result.data['snapshot']['deposit_remaining']),600)
        self.data.update(action='quote',idempotency_key=str(uuid4()))
        quote=self.post();self.assertEqual(Decimal(quote.data['deposit_available']),600)
    def test_bad_patient_reference_unconfirmed_funds_and_changed_quote_are_rejected(self):
        original=self.data.copy()
        for change in [{'patient_name':'Wrong patient'},{'deposit_reference':'missing'}]:
            self.data={**original,**change};self.assertEqual(self.post().status_code,400)
        self.data=original.copy();quote=self.post().data
        self.data.update(action='confirm',quoted_total=quote['total'],quoted_balance=quote['balance'],payment_received=False)
        self.assertEqual(self.post().status_code,400)
        self.data.update(payment_received=True,quoted_balance='1');self.assertEqual(self.post().status_code,400)
        self.assertFalse(DischargeSettlement.objects.exists())
    def test_three_charge_categories_are_supported_and_roles_are_enforced(self):
        self.data.update(rf_department='ophthalmology',rf_items=[{'code':'rf_02_001','quantity':1}])
        quote=self.post();self.assertEqual(quote.status_code,200,quote.data)
        self.assertEqual([row['head'] for row in quote.data['baskets']],['OH','RF','DRF'])
        self.client.force_authenticate(self.supervisor);self.assertEqual(self.post().status_code,403)
    def test_deposit_refund_history_blocks_application(self):
        request_refund(payment=self.payment,amount=100,reason='test',requested_by=self.cashier)
        self.assertEqual(self.post().status_code,400)

    def test_no_deposit_and_changed_idempotency_payload(self):
        self.data['deposit_reference']=''
        result=self.confirm();self.assertEqual(result.status_code,201,result.data)
        obj=DischargeSettlement.objects.get();self.assertEqual(obj.payment.amount,1500);self.assertEqual(obj.deposit_applied,0)
        self.data['patient_name']='Changed name';self.assertEqual(self.post().status_code,400)
    def test_deposit_linked_payments_cannot_be_deleted_or_seen_by_other_cashiers(self):
        result=self.confirm();self.assertEqual(result.status_code,201,result.data)
        obj=DischargeSettlement.objects.get()
        self.client.force_authenticate(self.admin)
        for payment in [self.payment,obj.payment]:self.assertEqual(self.client.delete(f'/api/v1/payments/{payment.pk}/').status_code,400)
        from apps.accounts.models import User
        other=User.objects.create_user(username='another-discharge-cashier',role='cashier')
        self.client.force_authenticate(other)
        self.assertEqual(self.client.get('/api/v1/'+result.data['print_url']).status_code,404)

    def test_overview_and_cashier_count_include_zero_balance_and_respect_dates_and_owner(self):
        self.data['drf_items']=[]
        response=self.confirm();self.assertEqual(response.status_code,201,response.data)
        self.assertIsNone(DischargeSettlement.objects.get().payment_id)
        for route in ['summary','cashier']:
            self.assertEqual(self.client.get(f'/api/v1/dashboard/{route}/?period=today').data['discharge_count'],1)
        from apps.accounts.models import User
        other=User.objects.create_user(username='other-counter-cashier',role='cashier')
        self.client.force_authenticate(other)
        self.assertEqual(self.client.get('/api/v1/dashboard/summary/?period=today').data['discharge_count'],0)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get('/api/v1/dashboard/summary/?period=today').data['discharge_count'],1)
        from django.utils import timezone
        from datetime import timedelta
        DischargeSettlement.objects.update(created_at=timezone.now()-timedelta(days=5))
        self.assertEqual(self.client.get('/api/v1/dashboard/summary/?period=today').data['discharge_count'],0)
        self.assertEqual(self.client.get('/api/v1/dashboard/summary/?period=all').data['discharge_count'],1)

    def test_discharge_count_excludes_reversed_balance_payments(self):
        result=self.confirm();self.assertEqual(result.status_code,201,result.data)
        self.assertEqual(self.client.get('/api/v1/dashboard/summary/?period=today').data['discharge_count'],1)
        Payment.objects.filter(pk=DischargeSettlement.objects.get().payment_id).update(status='reversed')
        self.assertEqual(self.client.get('/api/v1/dashboard/summary/?period=today').data['discharge_count'],0)
