from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.auditlog.models import AuditEvent
from apps.billing.models import Invoice, InvoiceItem
from apps.catalogue.models import Department, Service, TariffVersion
from apps.registry.models import Patient
from apps.common.models import CashCollectionEvidence, CashPoint, RecordedPayment, ServiceDelivery
from apps.operations.models import ApprovalDecision, ApprovalRequest, Refund
from .models import Payment, PaymentEvent, Receipt


class TransactionDeleteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.department = Department.objects.create(code="DEL", name="Deletion department")
        cls.admin = User.objects.create_user(username="delete-admin", role="super_admin", is_superuser=True)
        cls.finance = User.objects.create_user(username="delete-finance", role="finance", department=cls.department)
        cls.cashier = User.objects.create_user(username="delete-cashier", role="cashier", department=cls.department)
        cls.patient = Patient.objects.create(first_name="Delete", last_name="Patient", registered_by=cls.cashier)
        cls.service = Service.objects.create(code="DEL1", name="Deletion service", department=cls.department)
        TariffVersion.objects.create(service=cls.service, amount="100", is_approved=True, effective_from=timezone.now() - timedelta(days=1))

    def setUp(self):
        self.client = APIClient()
        self.invoice = Invoice.create_from_items(
            patient=self.patient, department=self.department,
            item_requests=[{"service": self.service}], created_by=self.cashier,
        )
        self.payment = Payment.objects.create(
            invoice=self.invoice, reference="DEL-PAY", idempotency_key="DEL-PAY",
            channel="cash", amount="100", status="confirmed",
            confirmed_at=timezone.now(), initiated_by=self.cashier,
        )
        self.invoice.status = "paid"
        self.invoice.amount_paid = "100"
        self.invoice.save()
        self.receipt = Receipt.objects.create(
            payment=self.payment, invoice=self.invoice,
            receipt_number="DEL-RECEIPT", verification_token="del-token", amount="100",
        )
        self.point = CashPoint.objects.create(name="Delete desk", location="Test", department=self.department)
        RecordedPayment.objects.create(
            payment=self.payment, cash_point=self.point, created_by=self.cashier,
            idempotency_key="DEL-CTX", fingerprint="del", approved_total=100, entered_total=100,
        )
        CashCollectionEvidence.objects.create(
            cash_point=self.point, payment=self.payment, recorded_by=self.cashier,
            evidence_reference="DEL-EVIDENCE",
        )
        PaymentEvent.objects.create(
            id="00000000-0000-0000-0000-000000000001", payment=self.payment,
            provider="test", provider_event_id="del-evt", event_type="confirmed",
            payload_digest="digest",
        )
        item = self.invoice.items.first()
        ServiceDelivery.objects.create(item=item, receipt=self.receipt, delivered_by=self.cashier)

    def url(self):
        return f"/api/v1/payments/{self.payment.pk}/"

    def test_non_admin_cannot_delete_transaction(self):
        for user in (self.finance, self.cashier):
            self.client.force_authenticate(user)
            response = self.client.delete(self.url())
            self.assertIn(response.status_code, (403, 405), user.role)
        self.assertTrue(Payment.objects.filter(pk=self.payment.pk).exists())

    def test_admin_can_delete_transaction_and_dependents(self):
        self.client.force_authenticate(self.admin)
        response = self.client.delete(self.url())
        self.assertEqual(response.status_code, 204, getattr(response, "data", None))
        self.assertFalse(Payment.objects.filter(pk=self.payment.pk).exists())
        self.assertFalse(Receipt.objects.filter(pk=self.receipt.pk).exists())
        self.assertFalse(Invoice.objects.filter(pk=self.invoice.pk).exists())
        self.assertFalse(InvoiceItem.objects.filter(invoice_id=self.invoice.pk).exists())
        self.assertFalse(RecordedPayment.objects.filter(payment_id=self.payment.pk).exists())
        self.assertFalse(CashCollectionEvidence.objects.filter(payment_id=self.payment.pk).exists())
        self.assertFalse(PaymentEvent.objects.filter(payment_id=self.payment.pk).exists())
        self.assertFalse(ServiceDelivery.objects.exists())
        self.assertTrue(AuditEvent.objects.filter(action="payment.deleted").exists())

    def test_admin_delete_removes_refund_and_approval(self):
        approval = ApprovalRequest.objects.create(
            request_type="refund", requested_by=self.finance,
            object_type="payments.Payment", object_id=str(self.payment.pk), reason="test",
        )
        ApprovalDecision.objects.create(request=approval, decided_by=self.admin, approved=True, reason="ok")
        Refund.objects.create(
            payment=self.payment, amount="10", reason="test", requested_by=self.finance, approval=approval,
        )
        self.client.force_authenticate(self.admin)
        response = self.client.delete(self.url())
        self.assertEqual(response.status_code, 204, getattr(response, "data", None))
        self.assertFalse(Refund.objects.filter(payment_id=self.payment.pk).exists())
        self.assertFalse(ApprovalRequest.objects.filter(pk=approval.pk).exists())
        self.assertFalse(ApprovalDecision.objects.filter(request_id=approval.pk).exists())
