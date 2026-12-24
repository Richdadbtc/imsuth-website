import json

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Q, F
from rest_framework import permissions, status, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.utils import extend_schema

from apps.accounts.models import User
from .models import Payment, Receipt
from .serializers import PaymentSerializer, ReceiptSerializer, TestWebhookResponseSerializer, TestWebhookSerializer
from .services import DeterministicTestAdapter, confirm_payment_event


class PaymentPermission(permissions.BasePermission):
    write_roles = {User.Role.CASHIER, User.Role.FINANCE}

    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False
        if request.method == "DELETE":
            return request.user.role == User.Role.SUPER_ADMIN
        return request.method in permissions.SAFE_METHODS or request.user.role in self.write_roles


class PaymentViewSet(viewsets.ModelViewSet):
    queryset = Payment.objects.select_related("invoice__patient", "invoice__department", "initiated_by", "receipt").prefetch_related("invoice__items").all()
    serializer_class = PaymentSerializer
    permission_classes = (PaymentPermission,)
    http_method_names = ("get", "post", "delete", "head", "options")
    @transaction.atomic
    def perform_create(self,serializer):
        from apps.auditlog.models import AuditEvent
        obj=serializer.save()
        AuditEvent.record("payment.intent_recorded",actor=self.request.user,obj=obj)

    def get_queryset(self):
        from apps.common.revenue_api import scoped
        rows=super().get_queryset().annotate(discharge_key=F('dischargesettlement__id')).exclude(dischargesettlement__deleted_at__isnull=False)
        if self.request.user.role=='cashier':return rows.filter(initiated_by=self.request.user)
        return scoped(rows, self.request.user, 'invoice__department_id')

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        """Permanently delete a transaction and its dependent records.

        Restricted to the Super Administrator. The full transaction graph is
        removed in dependency order (children first) because every foreign key
        is PROTECT. An append-only audit event is written before deletion so the
        removal itself remains traceable.
        """
        from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
        from apps.auditlog.models import AuditEvent
        from apps.billing.models import Invoice, InvoiceItem
        from apps.operations.models import ApprovalDecision, ApprovalRequest, ReconciliationItem, Refund, Reversal
        from .models import PaymentEvent, Receipt, ReceiptReprint
        from apps.common.models import CashCollectionEvidence, RecordedPayment, ServiceDelivery

        if request.user.role != User.Role.SUPER_ADMIN:
            raise DjangoPermissionDenied('Only a Super Administrator may delete transactions.')

        payment = self.get_object()
        from apps.common.models import DischargeSettlement
        settlement=DischargeSettlement.objects.filter(payment=payment).first()
        if settlement:
            from apps.common.discharge import delete_discharge
            delete_discharge(request,settlement.pk)
            return Response(status=204)
        if DischargeSettlement.objects.filter(deposit_receipt__payment=payment).exists():raise APIValidationError('The original deposit is linked to discharge history and cannot be deleted.')
        invoice = payment.invoice
        receipt_ids = list(Receipt.objects.filter(payment=payment).values_list('pk', flat=True))
        item_ids = list(InvoiceItem.objects.filter(invoice=invoice).values_list('pk', flat=True))

        # Capture identifying details for the audit trail before removal.
        AuditEvent.record(
            'payment.deleted',
            actor=request.user,
            obj=payment,
            request=request,
            reason='Super Administrator deleted transaction',
            metadata={
                'reference': payment.reference,
                'amount': str(payment.amount),
                'currency': payment.currency,
                'status': payment.status,
                'channel': payment.channel,
                'invoice_number': invoice.invoice_number,
                'receipt_numbers': list(Receipt.objects.filter(payment=payment).values_list('receipt_number', flat=True)),
            },
        )

        # Approval requests tied to this payment's refunds/reversals.
        approval_ids = list(
            ApprovalRequest.objects.filter(
                Q(refund__payment=payment) | Q(reversal__payment=payment)
            ).values_list('pk', flat=True)
        )

        # Delete children before parents to satisfy PROTECT constraints.
        ServiceDelivery.objects.filter(item_id__in=item_ids).delete()
        CashCollectionEvidence.objects.filter(payment=payment).delete()
        RecordedPayment.objects.filter(payment=payment).delete()
        ReconciliationItem.objects.filter(payment=payment).delete()
        Refund.objects.filter(payment=payment).delete()
        Reversal.objects.filter(payment=payment).delete()
        if approval_ids:
            ApprovalDecision.objects.filter(request_id__in=approval_ids).delete()
            ApprovalRequest.objects.filter(pk__in=approval_ids).delete()
        PaymentEvent.objects.filter(payment=payment).delete()
        ReceiptReprint.objects.filter(receipt_id__in=receipt_ids).delete()
        Receipt.objects.filter(payment=payment).delete()
        payment.delete()
        InvoiceItem.objects.filter(invoice=invoice).delete()
        invoice.delete()
        return Response(status=204)
    search_fields = ("reference", "provider_reference", "invoice__invoice_number", "invoice__patient__patient_id", "invoice__patient_name")
    filterset_fields = {"status":["exact","in"],"channel":["exact"],"provider":["exact"],"currency":["exact"],"invoice":["exact"],"invoice__patient":["exact"]}


class ReceiptViewSet(viewsets.ReadOnlyModelViewSet):
    filterset_fields=('payment','invoice')
    queryset = Receipt.objects.select_related("payment", "payment__initiated_by", "payment__recorded_context__cash_point", "payment__recorded_context__created_by", "invoice__patient", "invoice__department").prefetch_related("invoice__items").annotate(num_reprints=Count("reprints",distinct=True)).order_by("-issued_at", "pk")
    serializer_class = ReceiptSerializer
    permission_classes = (permissions.IsAuthenticated,)
    def get_queryset(self):
        from apps.common.revenue_api import scoped_receipts
        return scoped_receipts(super().get_queryset(), self.request.user)
    filterset_fields = ("payment", "invoice")
    search_fields = ("receipt_number", "payment__reference", "invoice__invoice_number", "invoice__patient_name", "invoice__patient__first_name", "invoice__patient__last_name", "invoice__department__name")


class TestWebhookView(APIView):
    authentication_classes = ()
    permission_classes = (permissions.AllowAny,)

    @extend_schema(request=TestWebhookSerializer, responses={200: TestWebhookResponseSerializer})
    def post(self, request):
        raw_body = request.body
        signature = request.headers.get("X-Test-Signature", "")
        try:
            payment, processed = confirm_payment_event(adapter=DeterministicTestAdapter(), raw_body=raw_body, signature=signature)
        except (PermissionDenied, ValidationError, json.JSONDecodeError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"payment": payment.reference, "status": payment.status, "processed": processed})


from rest_framework.decorators import action
from rest_framework import serializers
from rest_framework.exceptions import ValidationError as APIValidationError


@action(detail=True, methods=['post'])
def retry(self, request, pk=None):
    payment = self.get_object()
    if payment.status not in {'failed', 'expired'}:
        raise APIValidationError('Only failed or expired payments may be retried.')
    key = serializers.CharField(max_length=100).run_validation(request.data.get('idempotency_key'))
    try:
        obj = Payment.create_intent(invoice=payment.invoice, channel=payment.channel, initiated_by=request.user, idempotency_key=key, provider=payment.provider)
    except ValidationError as error:
        raise APIValidationError(error.messages)
    return Response(self.get_serializer(obj).data, status=201)


@action(detail=True, methods=['post'])
def verify(self, request, pk=None):
    payment = self.get_object()
    if payment.status == Payment.Status.CONFIRMED:
        return Response(self.get_serializer(payment).data)
    return Response({'detail':'Authoritative provider verification is not configured. Payment has not been confirmed.','status':payment.status},status=503)


PaymentViewSet.retry = retry
PaymentViewSet.verify = verify

@action(detail=True, methods=['get'], url_path='verification-status')
def verification_status(self,request,pk=None):
    obj=self.get_object()
    return Response({'id':str(obj.pk),'status':obj.status,'confirmed_at':obj.confirmed_at})

PaymentViewSet.verification_status=verification_status

@action(detail=True,methods=['get'],url_path='print')
def print_receipt(self,request,pk=None):
    from django.http import HttpResponse
    from django.template.loader import render_to_string
    from apps.auditlog.models import AuditEvent
    obj=self.get_object()
    if obj.payment.status != Payment.Status.CONFIRMED:
        raise APIValidationError('The underlying payment is not currently confirmed.')
    from .slip_reference import validate_slip_reference
    try:validate_slip_reference(obj.payment.submitted_reference,obj.payment.channel)
    except ValidationError as error:raise APIValidationError(error.messages) from error
    AuditEvent.record('receipt.print_viewed',actor=request.user,obj=obj)
    paper=request.query_params.get('paper','a4')
    if paper not in {'a4','thermal'}:raise APIValidationError('Choose A4 or thermal paper.')
    from .receipt_assets import receipt_images
    collection=getattr(obj.payment,'recorded_context',None)
    officer=collection.created_by if collection else obj.payment.initiated_by
    collection_details={'is_deposit':bool(collection and collection.sub_head=='deposit'),'overhead_breakdown':(collection.rf_breakdown or collection.drf_breakdown or collection.overhead_breakdown) if collection else {},'department_paid_for':obj.invoice.department.name,'cash_point_name':collection.cash_point.name if collection else 'Not recorded','recorded_by':(officer.get_full_name() or officer.username) if officer else 'Not recorded'}
    settlement=getattr(obj.payment,'dischargesettlement',None)
    collection_details['discharge']=settlement.snapshot if settlement else None
    html=render_to_string('paypoint/receipt.html',{'receipt':obj,'items':obj.invoice.items.all(),'thermal':paper=='thermal',**collection_details,**receipt_images(obj)})
    response=HttpResponse(html);response['Cache-Control']='private, no-store';return response

ReceiptViewSet.print_receipt=print_receipt
