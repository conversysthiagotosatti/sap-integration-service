from __future__ import annotations

import json

from django.db import models


class SoftdeskSyncState(models.Model):
    """
    Global poller cursor + health for a Softdesk scope (e.g. chamados).

    Separate rows allow future scopes (assets, comments) without schema churn.
    """

    scope = models.CharField(max_length=64, unique=True, default="chamados")
    # Incremental sync: last remote "updated at" (ISO string from API) or opaque watermark
    watermark = models.CharField(max_length=128, blank=True, default="")
    # Optional opaque pagination cursor for next poll (API-specific)
    page_cursor = models.CharField(max_length=512, blank=True, default="")
    last_poll_started_at = models.DateTimeField(null=True, blank=True)
    last_poll_finished_at = models.DateTimeField(null=True, blank=True)
    last_error_code = models.CharField(max_length=64, blank=True, default="")
    last_error_message = models.TextField(blank=True, default="")
    consecutive_failures = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("scope",)

    def __str__(self) -> str:
        return f"SoftdeskSyncState({self.scope})"


class SoftdeskChamadoState(models.Model):
    """
    Per-ticket fingerprint for change detection (polling diff engine).

    Not a full mirror of Softdesk — only what is needed to detect creates/updates cheaply.
    """

    external_id = models.CharField(max_length=128, unique=True, db_index=True)
    content_hash = models.CharField(max_length=64)
    remote_updated_at = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Softdesk chamado fingerprint"
        verbose_name_plural = "Softdesk chamado fingerprints"

    def __str__(self) -> str:
        return f"Chamado {self.external_id}"


class SoftdeskUltimosChamadosRun(models.Model):
    """Histórico de cada ciclo ``RetornaUltimosChamadosCliente`` + integração por dossiê."""

    class Status(models.TextChoices):
        RUNNING = "running", "Em execução"
        SUCCESS = "success", "Sucesso"
        PARTIAL = "partial", "Parcial"
        ERROR = "error", "Erro"

    class Trigger(models.TextChoices):
        CELERY = "celery", "Celery Beat"
        MANUAL = "manual", "Manual"
        API = "api", "API"

    trigger = models.CharField(max_length=32, default=Trigger.CELERY)
    cliente_softdesk_codigo = models.PositiveIntegerField(db_index=True)
    cliente_helpdesk_id = models.PositiveIntegerField(null=True, blank=True)
    cliente_helpdesk_origem = models.CharField(max_length=32, blank=True, default="")
    api_url = models.CharField(max_length=512, blank=True, default="")
    itens_api = models.PositiveIntegerField(default=0)
    chamados_unicos = models.PositiveIntegerField(default=0)
    ok_count = models.PositiveIntegerField(default=0)
    error_count = models.PositiveIntegerField(default=0)
    api_error = models.TextField(blank=True, default="")
    results_json = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.RUNNING,
        db_index=True,
    )
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-started_at",)
        verbose_name = "Ciclo últimos chamados Softdesk"
        verbose_name_plural = "Ciclos últimos chamados Softdesk"

    def __str__(self) -> str:
        return f"Ultimos #{self.pk} cliente={self.cliente_softdesk_codigo} ({self.status})"

    def results_list(self) -> list[dict]:
        if not self.results_json:
            return []
        try:
            data = json.loads(self.results_json)
            return data if isinstance(data, list) else []
        except (ValueError, TypeError):
            return []
