import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name="SavedTestResult",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("run_id", models.UUIDField()),
                ("kind", models.CharField(max_length=32)),
                ("format_version", models.PositiveSmallIntegerField()),
                ("parameters", models.JSONField()),
                ("result", models.JSONField()),
                ("calculated_at", models.DateTimeField()),
                ("saved_at", models.DateTimeField(auto_now_add=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "ordering": ("-saved_at", "-id"),
                "indexes": [models.Index(fields=["owner", "-saved_at", "-id"], name="saved_test_owner_recent_idx")],
                "constraints": [models.UniqueConstraint(fields=("owner", "run_id", "name"), name="saved_test_owner_run_name")],
            },
        ),
    ]
