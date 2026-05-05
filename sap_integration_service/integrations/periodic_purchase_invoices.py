"""
Ciclos periódicos: (1) buscar Purchase Invoices no SAP e gravar JSON + metadados;
(2) enviar importações pendentes para o PostgreSQL Conversys.

Usado por ``integrations.tasks`` (Celery Beat). A busca no SAP ignora DocEntries
já marcados com ``conversys_synced_at`` (ver ``sync_purchase_invoices``).
"""
from __future__ import annotations

import logging
import os
from typing import Any

from django.utils import timezone

from integrations.models import PurchaseInvoiceImport, SapClientCredential
from integrations.purchase_invoice_conversys import (
    conversys_nf_entrada_integration_ready,
    push_purchase_invoice_nf_entrada,
)
from integrations.purchase_invoices_sync import sync_purchase_invoices

logger = logging.getLogger(__name__)


def _periodic_enabled() -> bool:
    return os.environ.get("PURCHASE_INVOICE_PERIODIC_SYNC_ENABLED", "").lower() in (
        "1",
        "true",
        "yes",
    )


def _fetch_max_records() -> int:
    return max(1, min(int(os.environ.get("PURCHASE_INVOICE_PERIODIC_FETCH_MAX", "80")), 2000))


def _fetch_page_size() -> int:
    return max(5, min(int(os.environ.get("PURCHASE_INVOICE_PERIODIC_FETCH_PAGE_SIZE", "20")), 500))


def _push_batch_size() -> int:
    return max(1, min(int(os.environ.get("PURCHASE_INVOICE_PERIODIC_PUSH_BATCH", "25")), 500))


def run_sap_fetch_cycle() -> dict[str, Any]:
    """
    Para cada ``SapClientCredential`` ativo: importa notas do SAP, excluindo DocEntries
    já integrados ao Conversys (não regravam JSON / metadados para esses).
    """
    if not _periodic_enabled():
        return {"ok": True, "skipped": True, "reason": "PURCHASE_INVOICE_PERIODIC_SYNC_ENABLED off"}

    companies = list(
        SapClientCredential.objects.filter(active=True)
        .order_by("company_id")
        .values_list("company_id", flat=True)
    )
    if not companies:
        return {"ok": True, "skipped": True, "reason": "no_active_sap_credentials"}

    summary: dict[str, Any] = {"ok": True, "companies": len(companies), "results": []}
    for cid in companies:
        try:
            r = sync_purchase_invoices(
                cid,
                page_size=_fetch_page_size(),
                max_records=_fetch_max_records(),
                exclude_conversys_integrated=True,
            )
            summary["results"].append({"company_id": cid, **r})
            logger.info(
                "periodic_pi.sap_fetch",
                extra={
                    "company_id": cid,
                    "fetched": r.get("fetched"),
                    "inserted": r.get("inserted"),
                    "updated": r.get("updated"),
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("periodic_pi.sap_fetch_failed", extra={"company_id": cid})
            summary["results"].append({"company_id": cid, "ok": False, "error": str(exc)[:500]})
            summary["ok"] = False

    return summary


def run_conversys_push_cycle() -> dict[str, Any]:
    """
    Grava no PostgreSQL Conversys até ``PURCHASE_INVOICE_PERIODIC_PUSH_BATCH`` notas
    pendentes (``conversys_synced_at`` nulo), em ordem de ``id``.
    """
    if not _periodic_enabled():
        return {"ok": True, "skipped": True, "reason": "PURCHASE_INVOICE_PERIODIC_SYNC_ENABLED off"}

    if not conversys_nf_entrada_integration_ready():
        return {"ok": True, "skipped": True, "reason": "conversys_nf_entrada_not_configured"}

    batch = _push_batch_size()
    pending = list(
        PurchaseInvoiceImport.objects.filter(conversys_synced_at__isnull=True)
        .order_by("id")[:batch]
    )

    pushed = 0
    errors: list[dict[str, Any]] = []
    for row in pending:
        path = row.absolute_json_path()
        if not path.is_file():
            errors.append({"pk": row.pk, "detail": "json_missing"})
            continue
        try:
            result = push_purchase_invoice_nf_entrada(
                row, client_company_id=(row.company_id or "").strip()
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("periodic_pi.conversys_push_failed", extra={"pk": row.pk})
            errors.append({"pk": row.pk, "detail": str(exc)[:500]})
            continue

        if result.get("ok"):
            PurchaseInvoiceImport.objects.filter(pk=row.pk).update(
                conversys_synced_at=timezone.now()
            )
            pushed += 1
        else:
            errors.append({"pk": row.pk, "detail": (result.get("detail") or "")[:500]})

    logger.info(
        "periodic_pi.conversys_push",
        extra={"batch_limit": batch, "pushed": pushed, "errors": len(errors)},
    )
    return {
        "ok": len(errors) == 0,
        "pending_seen": len(pending),
        "pushed": pushed,
        "errors": errors[:20],
    }
