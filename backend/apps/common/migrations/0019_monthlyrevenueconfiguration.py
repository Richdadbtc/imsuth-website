import uuid
from django.db import migrations, models
class Migration(migrations.Migration):
    dependencies=[('common','0018_recordedpayment_deposit_receipt')]
    operations=[migrations.CreateModel(name='MonthlyRevenueConfiguration',fields=[('id',models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False,serialize=False)),('created_at',models.DateTimeField(auto_now_add=True)),('updated_at',models.DateTimeField(auto_now=True)),('year',models.PositiveIntegerField(unique=True)),('revision',models.PositiveIntegerField(default=0)),('budgets',models.JSONField(default=dict)),('targets',models.JSONField(default=dict)),('mappings',models.JSONField(default=dict))])]
