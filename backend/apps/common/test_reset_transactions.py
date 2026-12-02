import io
from django.test import TestCase
from django.core.management import call_command
from django.core.management.base import CommandError
from apps.accounts.models import User
from apps.catalogue.models import Department
from apps.payments.models import Payment,Receipt
from apps.billing.models import Invoice
from apps.operations.models import ApprovalRequest,ApprovalDecision
from apps.auditlog.models import AuditEvent
from . import test_revenue_api

class ResetTransactionsTests(TestCase):
    @classmethod
    def setUpTestData(cls):test_revenue_api.RevenueControlTests.setUpTestData.__func__(cls)
    def test_dry_run_and_confirmation_guard(self):
        call_command('reset_test_transactions',stdout=io.StringIO())
        self.assertTrue(Payment.objects.exists())
        with self.assertRaises(CommandError):call_command('reset_test_transactions',apply=True,stdout=io.StringIO())
        self.assertTrue(Receipt.objects.exists())
    def test_reset_preserves_accounts_catalogue_and_catalogue_approvals(self):
        counts=(User.objects.count(),Department.objects.count())
        kept=ApprovalRequest.objects.create(request_type='catalogue_activation',requested_by=self.admin,object_type='catalogue',object_id='test',reason='test')
        ApprovalDecision.objects.create(request=kept,decided_by=self.admin,approved=True,reason='test')
        removed=ApprovalRequest.objects.create(request_type='refund',requested_by=self.admin,object_type='payments.Payment',object_id=str(self.payment.pk),reason='test')
        ApprovalDecision.objects.create(request=removed,decided_by=self.admin,approved=False,reason='test')
        AuditEvent.record('synthetic.before_reset',actor=self.admin)
        call_command('reset_test_transactions',apply=True,confirm='ALL_LIVE_TRANSACTIONS_ARE_TEST',backup_reference='verified-test-backup.dump',stdout=io.StringIO())
        self.assertFalse(Payment.objects.exists());self.assertFalse(Invoice.objects.exists());self.assertFalse(Receipt.objects.exists())
        self.assertEqual((User.objects.count(),Department.objects.count()),counts)
        self.assertTrue(ApprovalRequest.objects.filter(pk=kept.pk).exists())
        self.assertTrue(ApprovalDecision.objects.filter(request=kept).exists())
        self.assertFalse(ApprovalRequest.objects.filter(pk=removed.pk).exists())
        self.assertTrue(AuditEvent.objects.filter(action='synthetic.before_reset').exists())
        self.assertTrue(AuditEvent.objects.filter(action='maintenance.test_transactions_reset').exists())
