"""Explicit maintenance-only financial reset; dry-run unless --apply is supplied."""
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from apps.auditlog.models import AuditEvent

LABELS=['common.DischargeSettlement','common.RecordedPayment','common.CashCollectionEvidence','common.ServiceDelivery','common.CashOrder','common.Alert','billing.BillingCorrectionRequest','billing.InvoiceItem','billing.Invoice','payments.PaymentEvent','payments.ReceiptReprint','payments.Receipt','payments.Payment','operations.Refund','operations.Reversal','operations.ReconciliationItem','operations.ReconciliationBatch','operations.Settlement']

class Command(BaseCommand):
    help='Preview or clear ALL test financial transactions. Requires maintenance mode and a verified backup.'
    def add_arguments(self,parser):
        parser.add_argument('--apply',action='store_true')
        parser.add_argument('--confirm',default='')
        parser.add_argument('--backup-reference',default='')
    @transaction.atomic
    def handle(self,*args,**options):
        models=[apps.get_model(label) for label in LABELS]
        approval=apps.get_model('operations.ApprovalRequest');decision=apps.get_model('operations.ApprovalDecision')
        models += [decision,approval]
        if options['apply']:
            if options['confirm']!='ALL_LIVE_TRANSACTIONS_ARE_TEST' or not options['backup_reference'].strip():raise CommandError('Supply the exact confirmation and reference to a completed, verified database backup. Stop PayPoint traffic and workers first.')
            if connection.vendor=='postgresql':
                tables=', '.join(connection.ops.quote_name(model._meta.db_table) for model in models)
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    cursor.execute('LOCK TABLE '+tables+' IN ACCESS EXCLUSIVE MODE')
        approvals=approval.objects.exclude(request_type='catalogue_activation')
        queries={model:model.objects.all() for model in models}
        queries[approval]=approvals
        queries[decision]=decision.objects.filter(request_id__in=approvals.values('pk'))
        counts={model._meta.label:query.count() for model,query in queries.items()}
        for label,count in counts.items():self.stdout.write(f'{label}: {count}')
        if not options['apply']:
            self.stdout.write('DRY RUN ONLY. Nothing deleted. Accounts, patients, catalogue, audit history, report setup and sequences will be preserved.')
            return
        remaining=set(models);ordered=[]
        while remaining:
            ready=[model for model in remaining if not any(field.is_relation and field.concrete and field.related_model is model for child in remaining if child is not model for field in child._meta.fields)]
            if not ready:raise CommandError('Unexpected dependency cycle; reset rolled back.')
            ordered.extend(ready);remaining.difference_update(ready)
        for model in ordered:queries[model]._raw_delete(connection.alias)
        if any(queries[model].exists() for model in models):raise CommandError('Reset verification failed; rolled back.')
        AuditEvent.record('maintenance.test_transactions_reset',metadata={'counts':counts,'backup_reference':options['backup_reference'],'receipt_sequences_preserved':True})
        self.stdout.write(self.style.SUCCESS('Test financial transactions cleared. Audit history and setup preserved.'))
