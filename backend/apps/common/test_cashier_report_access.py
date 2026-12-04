from decimal import Decimal
from django.test import TestCase
from rest_framework.test import APIClient
from apps.payments.models import Payment
from . import test_revenue_api

class CashierReportAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):test_revenue_api.RevenueControlTests.setUpTestData.__func__(cls)
    def setUp(self):
        self.client=APIClient();self.client.force_login(self.cashier)
        Payment.objects.create(invoice=self.invoice,reference='OTHER-REPORT',idempotency_key='OTHER-REPORT',amount=999,channel='cash',status='confirmed',initiated_by=self.finance)
    def test_role_navigation_catalogue_and_personal_report_exports(self):
        from apps.accounts.page_access import allowed_pages
        self.assertIn('reports-cashier',allowed_pages(self.cashier))
        self.assertNotIn('reports-revenue',allowed_pages(self.cashier))
        self.assertEqual([r['id'] for r in self.client.get('/api/v1/reports/').data['reports']],['cashier-collection'])
        for alias in ['cashiers','cashier-collection']:
            url=f'/api/v1/reports/{alias}/'
            data=self.client.get(url).data
            self.assertEqual(data['count'],1);self.assertEqual(Decimal(str(data['summary']['collected'])),Decimal('100'))
            self.assertEqual(self.client.get(url,{'cashier':self.finance.pk}).data['count'],0)
            for export in ['csv','print']:
                response=self.client.get(url,{'export':export});self.assertEqual(response.status_code,200)
                self.assertNotIn('OTHER-REPORT',response.content.decode())
        for kind in ['revenue','departments','audit','activity','monthly-returns']:
            self.assertEqual(self.client.get(f'/api/v1/reports/{kind}/').status_code,403)
    def test_explicit_page_restrictions_remain_authoritative(self):
        self.cashier.page_access=['reports-cashier'];self.cashier.save()
        self.assertEqual(self.client.get('/api/v1/reports/cashiers/').status_code,200)
        self.cashier.page_access=['dashboard-cashier'];self.cashier.save()
        self.assertEqual(self.client.get('/api/v1/reports/cashiers/').status_code,403)
