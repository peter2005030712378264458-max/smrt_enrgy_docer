from django.conf import settings
from django.db import models


class SavedTestResult(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=120)
    run_id = models.UUIDField()
    kind = models.CharField(max_length=32)
    format_version = models.PositiveSmallIntegerField()
    parameters = models.JSONField()
    result = models.JSONField()
    calculated_at = models.DateTimeField()
    saved_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-saved_at", "-id")
        indexes = [models.Index(fields=("owner", "-saved_at", "-id"), name="saved_test_owner_recent_idx")]
        constraints = [models.UniqueConstraint(fields=("owner", "run_id", "name"), name="saved_test_owner_run_name")]

