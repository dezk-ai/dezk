"""Retained v1 observation recovery attempts; conditional operator authority."""
from django.db import models


class Attempts(models.Model):
    recovery = models.UUIDField(primary_key=True)
    request_sha256 = models.TextField()
    epoch = models.BigIntegerField()
    database_identity = models.UUIDField()

    runtime_privileges = frozenset()
    runtime_updates = frozenset()

    class Meta:
        db_table = 'attempts'
