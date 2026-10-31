from django.db import migrations, models
import django.db.models.deletion


def migrate_distributor_names(apps, schema_editor):
    Batch = apps.get_model("inventory", "Batch")
    Distributor = apps.get_model("inventory", "Distributor")
    distributors_by_name = {}
    names_to_migrate = {}
    legacy_names = (
        Batch.objects.exclude(legacy_distributor="")
        .values_list("legacy_distributor", flat=True)
        .distinct()
    )
    for legacy_name in legacy_names:
        name = " ".join(legacy_name.split())
        if not name:
            continue
        key = name.casefold()
        distributor_id = distributors_by_name.get(key)
        if distributor_id is None:
            distributor, _ = Distributor.objects.get_or_create(
                name=name,
                defaults={"phone": "", "address": ""},
            )
            distributor_id = distributor.pk
            distributors_by_name[key] = distributor_id
        names_to_migrate[legacy_name] = distributor_id
    for legacy_name, distributor_id in names_to_migrate.items():
        Batch.objects.filter(legacy_distributor=legacy_name).update(
            distributor_id=distributor_id
        )


def restore_distributor_names(apps, schema_editor):
    Batch = apps.get_model("inventory", "Batch")
    batches = list(
        Batch.objects.select_related("distributor").values_list(
            "pk", "distributor__name"
        )
    )
    for batch_id, distributor_name in batches:
        Batch.objects.filter(pk=batch_id).update(
            legacy_distributor=distributor_name or ""
        )


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0002_alter_batch_mrp"),
    ]

    operations = [
        migrations.RenameField(
            model_name="batch",
            old_name="distributor",
            new_name="legacy_distributor",
        ),
        migrations.CreateModel(
            name="Distributor",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("name", models.CharField(max_length=120, unique=True)),
                ("phone", models.CharField(blank=True, max_length=30)),
                ("address", models.TextField(blank=True)),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.AddField(
            model_name="batch",
            name="distributor",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="batches",
                to="inventory.distributor",
            ),
        ),
        migrations.RunPython(migrate_distributor_names, restore_distributor_names),
        migrations.RemoveField(
            model_name="batch",
            name="legacy_distributor",
        ),
    ]
