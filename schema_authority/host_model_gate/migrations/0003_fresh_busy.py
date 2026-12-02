# A fresh store writes busy 2, "no attempt recorded", so that it is not a crash quarantine.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('host_model_gate', '0002_binding_triggers'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='gate',
            name='host_model_gate_c6',
        ),
        migrations.AddConstraint(
            model_name='gate',
            constraint=models.CheckConstraint(condition=models.Q(('busy__in', (0, 1, 2))), name='host_model_gate_c6'),
        ),
    ]
