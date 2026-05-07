from __future__ import annotations

import json

from django.db import models


class SoftdeskUserSyncValidationLog(models.Model):
    class Status(models.TextChoices):
        SUCCESS = "success", "Sucesso"
        ERROR = "error", "Erro"

    company_id = models.CharField(max_length=64, db_index=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.SUCCESS, db_index=True)
    requested_by = models.CharField(max_length=150, blank=True)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField()

    total_api = models.IntegerField(default=0)
    updated = models.IntegerField(default=0)
    unchanged = models.IntegerField(default=0)
    not_found = models.IntegerField(default=0)
    skipped = models.IntegerField(default=0)

    error_detail = models.TextField(blank=True)
    errors_sample = models.JSONField(default=list, blank=True)
    result_payload = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = "softdesk_user_sync_validation_logs"
        ordering = ("-started_at", "-id")
        verbose_name = "Validação Sync Usuários Softdesk"
        verbose_name_plural = "Validação Sync Usuários Softdesk"

    def __str__(self) -> str:
        return f"{self.company_id} | {self.status} | {self.started_at:%Y-%m-%d %H:%M:%S}"

    @property
    def duration_ms(self) -> int:
        delta = self.finished_at - self.started_at
        return max(0, int(delta.total_seconds() * 1000))

    @property
    def errors_pretty(self) -> str:
        if self.error_detail:
            return self.error_detail
        if isinstance(self.errors_sample, list) and self.errors_sample:
            return "\n".join(str(x) for x in self.errors_sample[:50])
        return "—"

    @property
    def result_pretty(self) -> str:
        if not isinstance(self.result_payload, dict) or not self.result_payload:
            return "{}"
        return json.dumps(self.result_payload, ensure_ascii=False, indent=2)
