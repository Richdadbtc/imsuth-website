from decimal import Decimal
from uuid import uuid4
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from apps.billing.models import Invoice, InvoiceItem
from apps.payments.models import Receipt
from .models import CashPoint, RecordedPayment, Alert
from .test_revenue_api import RevenueControlTests
from .overhead import CATALOGUE


class OverheadPaymentTests(TestCase):
    @classmethod
    def setUpTestData(cls):RevenueControlTests.setUpTestData.__func__(cls)
    def setUp(self):
        self.client=APIClient();self.client.force_authenticate(self.cashier)
        self.data={'patient_name':'Synthetic Over-head patient','department':str(self.dep.pk),'sub_head':'overhead','cash_point':str(CashPoint.objects.get(name='OPD CASH POINT').pk),'quantity':1,'channel':'cash','amount':'1000','payment_received':True,'overhead_items':[{'code':'consultation','quantity':1}],'reported_paid_at':timezone.now().isoformat(),'idempotency_key':str(uuid4())}
    def post(self):return self.client.post('/api/v1/record-payment/',self.data,format='json')

    def test_catalogue_fixed_prices_multiple_lines_zero_item_and_idempotency(self):
        setup=self.client.get('/api/v1/record-payment/').data
        self.assertEqual(len(setup['overhead_catalogue']['items']),60)
        self.data.update(overhead_items=[{'code':'consultation'},{'code':'folder'},{'code':'report_staff'}],amount='2000')
        result=self.post();self.assertEqual(result.status_code,201,result.data)
        context=RecordedPayment.objects.get();items=list(context.payment.invoice.items.all())
        self.assertEqual(len(items),3)
        self.assertEqual(sum(item.line_total for item in items),Decimal('2000'))
        self.assertEqual(next(item for item in items if item.service_code=='OH-report_staff').unit_amount,0)
        self.assertEqual(context.overhead_breakdown['version'],CATALOGUE['version'])
        self.assertEqual(self.post().data['payment']['id'],result.data['payment']['id'])
        self.assertEqual(RecordedPayment.objects.count(),1)
        printed=self.client.get(f'/api/v1/receipts/{context.payment.receipt.pk}/print/')
        self.assertContains(printed,'Excuse duty for staff')
        self.assertContains(printed,'Over-head subtotal: NGN 2000.00')
        self.assertFalse(Alert.objects.filter(related_id=str(context.payment_id)).exists())

    def test_total_days_tiers_surcharge_and_patient_discount_are_server_calculated(self):
        self.data.update(patient_type='nhis',overhead_items=[{'code':'doctor_ae','quantity':3},{'code':'nursing_ae','quantity':3},{'code':'surcharge'}],amount='31680')
        result=self.post();self.assertEqual(result.status_code,201,result.data)
        context=RecordedPayment.objects.get();snapshot=context.overhead_breakdown
        self.assertEqual(snapshot['subtotal'],'32000.00')
        self.assertEqual(snapshot['surcharge'],'3200.00')
        self.assertEqual(context.base_total,Decimal('35200'))
        self.assertEqual(context.discount_total,Decimal('3520'))
        self.assertEqual(sum(item.line_total for item in context.payment.invoice.items.all()),Decimal('31680'))
        self.assertIn('3 days',context.payment.invoice.items.get(service_code='OH-doctor_ae').description)
        printed=self.client.get(f'/api/v1/receipts/{context.payment.receipt.pk}/print/')
        self.assertContains(printed,'Over-head charges before patient discount')
        self.assertContains(printed,'20000.00')
        self.assertContains(printed,'3200.00')
        self.assertContains(printed,'31680.00')

    def test_editable_prices_quantities_weekly_fees_and_line_rounding(self):
        self.data.update(patient_type='imshia',overhead_items=[{'code':'phototherapy','quantity':3,'unit_amount':'0.05'},{'code':'dustbin','quantity':2}],amount='540.14')
        self.assertEqual(self.post().status_code,400)
        self.data['amount']='540.13'
        result=self.post();self.assertEqual(result.status_code,201,result.data)
        context=RecordedPayment.objects.get()
        self.assertEqual(sum(item.line_total for item in context.payment.invoice.items.all()),Decimal('540.13'))
        self.assertTrue(Alert.objects.filter(related_id=str(context.payment_id)).exists())
        self.assertEqual(context.base_total,Decimal('600.15'))
        self.assertEqual(context.discount_total,Decimal('60.02'))

    def test_rejects_tampering_bad_codes_duplicates_missing_editable_price_and_wrong_head(self):
        cases=[([{'code':'consultation','unit_amount':'1'}],'overhead'),([{'code':'unknown'}],'overhead'),([{'code':'card'},{'code':'card'}],'overhead'),([{'code':'phototherapy'}],'overhead'),([{'code':'consultation'}],'rf'),([{'code':'report_staff'}],'overhead')]
        before=Invoice.objects.count()
        for rows,head in cases:
            self.data.update(overhead_items=rows,sub_head=head,idempotency_key=str(uuid4()))
            response=self.post();self.assertEqual(response.status_code,400,response.data)
            self.assertEqual(Invoice.objects.count(),before)

    def test_operation_fees_are_fixed_and_cs_booked_unbooked_are_receipted(self):
        self.data.update(overhead_items=[{'code':'operation_minor'},{'code':'operation_elective'},{'code':'operation_unbooked'}],amount='190600')
        response=self.post();self.assertEqual(response.status_code,201,response.data)
        context=RecordedPayment.objects.get()
        printed=self.client.get(f'/api/v1/receipts/{context.payment.receipt.pk}/print/')
        self.assertContains(printed,'C/S booked');self.assertContains(printed,'C/S unbooked');self.assertContains(printed,'20600')
        self.data.update(overhead_items=[{'code':'operation_minor','unit_amount':'1'}],amount='1',idempotency_key=str(uuid4()))
        self.assertEqual(self.post().status_code,400)

    def test_other_operation_accepts_entered_price_and_receipts_it(self):
        self.data.update(overhead_items=[{'code':'operation_others','unit_amount':'12345.67'}],amount='12345.67')
        result=self.post();self.assertEqual(result.status_code,201,result.data)
        context=RecordedPayment.objects.get()
        self.assertEqual(context.payment.amount,Decimal('12345.67'))
        printed=self.client.get(f'/api/v1/receipts/{context.payment.receipt.pk}/print/')
        self.assertContains(printed,'Operation fee — OTHERS');self.assertContains(printed,'12345.67')
        for row in [{'code':'operation_others'},{'code':'operation_others','unit_amount':'0'},{'code':'operation_others','unit_amount':'-1'}]:
            self.data.update(overhead_items=[row],idempotency_key=str(uuid4()))
            self.assertEqual(self.post().status_code,400)

    def test_anc_registration_packages_have_correct_totals_and_receipt_breakdowns(self):
        for code,total,parts in [('anc_registration_new','5250',['ANC NGN 2750','Consultation NGN 1000','Folder NGN 1000','DDM NGN 500']),('anc_registration_old','4250',['ANC NGN 2750','Consultation NGN 1000','DDM NGN 500'])]:
            self.data.update(overhead_items=[{'code':code}],amount=total,idempotency_key=str(uuid4()))
            response=self.post();self.assertEqual(response.status_code,201,response.data)
            context=RecordedPayment.objects.get(payment_id=response.data['payment']['id'])
            self.assertEqual(context.payment.amount,Decimal(total))
            printed=self.client.get(f'/api/v1/receipts/{context.payment.receipt.pk}/print/')
            for part in parts:self.assertContains(printed,part)
            if code.endswith('_old'):self.assertNotContains(printed,'Folder NGN 1000')
        self.data.update(patient_type='nhis',overhead_items=[{'code':'anc_registration_new'}],amount='4725',idempotency_key=str(uuid4()))
        response=self.post();self.assertEqual(response.status_code,201,response.data)

    def test_others_requires_description_price_and_quantity_and_prints_description(self):
        self.data.update(overhead_items=[{'code':'others','quantity':3,'unit_amount':'250.00','description':'Custom hospital service'}],amount='750.00')
        response=self.post();self.assertEqual(response.status_code,201,response.data)
        context=RecordedPayment.objects.get(payment_id=response.data['payment']['id'])
        self.assertEqual(context.overhead_breakdown['net_total'],'750.00')
        self.assertIn('Custom hospital service',context.payment.invoice.items.get().description)
        self.assertContains(self.client.get(f'/api/v1/receipts/{context.payment.receipt.pk}/print/'),'Custom hospital service')
        for selection in [{'code':'others','quantity':1,'unit_amount':'250'},{'code':'others','quantity':1,'description':'Other service'},{'code':'others','quantity':0,'unit_amount':'250','description':'Other service'}]:
            self.data.update(overhead_items=[selection],idempotency_key=str(uuid4()))
            self.assertEqual(self.post().status_code,400)
