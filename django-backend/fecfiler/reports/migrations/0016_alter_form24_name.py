from django.db import migrations, models
from django.db.models.functions import Length, Substr
import django_migration_linter as linter


def truncate_form24_names(apps, schema_editor):
    form_24_model = apps.get_model("reports", "Form24")
    form_24_model.objects.alias(name_len=Length("name")).filter(name_len__gt=49).update(
        name=Substr("name", 1, 49)
    )


class Migration(migrations.Migration):
    dependencies = [
        ("reports", "0015_form3_next_election_cycle"),
    ]

    operations = [
        linter.IgnoreMigration(),
        migrations.RunPython(
            truncate_form24_names,
            reverse_code=migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="form24",
            name="name",
            field=models.CharField(max_length=49),
        ),
    ]
