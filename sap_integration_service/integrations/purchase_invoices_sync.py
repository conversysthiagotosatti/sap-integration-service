"""
Importa Purchase Invoices do SAP B1 Service Layer (GET ``PurchaseInvoices``),
grava JSON por DocEntry em ``MEDIA_ROOT`` e metadados em ``PurchaseInvoiceImport``.
"""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import quote
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from integrations import sap_client
from integrations.models import PurchaseInvoiceImport

logger = logging.getLogger(__name__)

_SAFE_COMPANY_DIR = re.compile(r"[^\w.-]+")


def _safe_company_segment(company_id: str) -> str:
    s = _SAFE_COMPANY_DIR.sub("_", (company_id or "").strip())[:120]
    return s or "tenant"


def _coerce_doc_entry(row: dict[str, Any]) -> int | None:
    for k in ("DocEntry", "docEntry"):
        v = row.get(k)
        if v is None:
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            return None
    return None


def _coerce_doc_num(row: dict[str, Any]) -> int | None:
    for k in ("DocNum", "docNum"):
        v = row.get(k)
        if v is None:
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            return None
    return None


def _coerce_card_code(row: dict[str, Any]) -> str:
    for k in ("CardCode", "cardCode"):
        v = row.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()[:64]
    return ""


def _coerce_doc_date(row: dict[str, Any]) -> date | None:
    for k in ("DocDate", "docDate"):
        v = row.get(k)
        if v is None:
            continue
        if isinstance(v, datetime):
            return v.date()
        if isinstance(v, date):
            return v
        parsed = parse_date(str(v)[:32])
        if parsed:
            return parsed
    return None


def _coerce_doc_total(row: dict[str, Any]) -> Decimal | None:
    for k in ("DocTotal", "docTotal"):
        v = row.get(k)
        if v is None:
            continue
        try:
            return Decimal(str(v))
        except (InvalidOperation, TypeError, ValueError):
            return None
    return None


def fetch_purchase_invoices_slice(
    company_id: str,
    *,
    page_size: int = 20,
    max_records: int = 200,
    exclude_doc_entries: frozenset[int] | set[int] | None = None,
    max_odata_exclusions: int = 48,
) -> list[dict[str, Any]]:
    """
    GET ``PurchaseInvoices`` com ``$top`` / ``$skip`` até ``max_records`` documentos.

    ``exclude_doc_entries``: DocEntries que não devem constar no resultado (ex.: já
    integrados ao Conversys). Usa ``$filter`` no OData com até ``max_odata_exclusions``
    valores (maiores DocEntry primeiro) e filtra o restante no cliente após a resposta.
    """
    cid = (company_id or "").strip()
    if not cid:
        raise ValueError("company_id é obrigatório.")
    ps = max(1, min(int(page_size), 500))
    cap = max(1, min(int(max_records), 5000))
    ex: set[int] = set(int(x) for x in (exclude_doc_entries or set()))
    odata_cap = max(1, min(int(max_odata_exclusions), 120))
    odata_subset: list[int] = []
    if ex:
        odata_subset = sorted(ex, reverse=True)[:odata_cap]
        filt = " and ".join(f"DocEntry ne {de}" for de in odata_subset)
        filter_qs = quote(filt, safe="")
    else:
        filter_qs = ""

    out: list[dict[str, Any]] = []
    skip = 0
    while len(out) < cap:
        take = min(ps, cap - len(out))
        if filter_qs:
            endpoint = (
                f"PurchaseInvoices?$filter={filter_qs}"
                f"&$orderby=DocEntry%20desc&$top={take}&$skip={skip}"
            )
        else:
            endpoint = f"PurchaseInvoices?$orderby=DocEntry%20desc&$top={take}&$skip={skip}"
        resp = sap_client.request(cid, "GET", endpoint)
        if resp.status_code >= 400:
            raise RuntimeError(
                f"SAP PurchaseInvoices HTTP {resp.status_code}: {repr(resp.data)}"[:2000]
            )
        data = resp.data if isinstance(resp.data, dict) else {}
        batch = data.get("value")
        if not isinstance(batch, list):
            if skip == 0:
                raise RuntimeError("Resposta SAP sem lista 'value' em PurchaseInvoices.")
            break
        for item in batch:
            if not isinstance(item, dict):
                continue
            de = _coerce_doc_entry(item)
            if de is not None and de in ex:
                continue
            out.append(item)
            if len(out) >= cap:
                break
        if len(batch) < take:
            break
        skip += take

    return out


@transaction.atomic
def sync_purchase_invoices(
    company_id: str,
    *,
    page_size: int = 20,
    max_records: int = 200,
    exclude_conversys_integrated: bool = False,
) -> dict[str, Any]:
    """
    Busca notas de compra, grava JSON em ``MEDIA_ROOT/sap_purchase_invoices/<company>/`` e upsert em DB.

    Com ``exclude_conversys_integrated=True`` (ciclo Celery), não reprocessa DocEntries
    que já tenham ``conversys_synced_at`` preenchido (nem grava JSON de novo).
    """
    cid = (company_id or "").strip()
    if not cid:
        raise ValueError("company_id é obrigatório.")

    media_root = Path(settings.MEDIA_ROOT)
    media_root.mkdir(parents=True, exist_ok=True)
    company_seg = _safe_company_segment(cid)

    integrated_ids: frozenset[int] | None = None
    if exclude_conversys_integrated:
        integrated_ids = frozenset(
            PurchaseInvoiceImport.objects.filter(
                company_id=cid,
                conversys_synced_at__isnull=False,
            ).values_list("doc_entry", flat=True),
        )

    rows = fetch_purchase_invoices_slice(
        cid,
        page_size=page_size,
        max_records=max_records,
        exclude_doc_entries=integrated_ids,
    )
    inserted = 0
    updated = 0
    skipped = 0
    errors: list[str] = []

    for row in rows:
        doc_entry = _coerce_doc_entry(row)
        if doc_entry is None:
            skipped += 1
            errors.append(f"registro sem DocEntry: {row!r}"[:300])
            continue

        if integrated_ids is not None and doc_entry in integrated_ids:
            skipped += 1
            continue

        rel = Path("sap_purchase_invoices") / company_seg / f"{doc_entry}.json"
        full_path = media_root / rel
        full_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            payload = json.dumps(row, ensure_ascii=False, indent=2, default=str).encode("utf-8")
            full_path.write_bytes(payload)
        except (OSError, TypeError, ValueError) as exc:
            skipped += 1
            errors.append(f"DocEntry {doc_entry}: escrita JSON falhou: {exc}"[:300])
            continue

        now = timezone.now()
        defaults = {
            "doc_num": _coerce_doc_num(row),
            "card_code": _coerce_card_code(row),
            "doc_date": _coerce_doc_date(row),
            "doc_total": _coerce_doc_total(row),
            "json_relative_path": rel.as_posix(),
            "synced_at": now,
        }
        _obj, created = PurchaseInvoiceImport.objects.update_or_create(
            company_id=cid,
            doc_entry=doc_entry,
            defaults=defaults,
        )
        if created:
            inserted += 1
        else:
            updated += 1

    logger.info(
        "purchase_invoices_sync.done",
        extra={
            "company_id": cid,
            "inserted": inserted,
            "updated": updated,
            "skipped": skipped,
            "fetched": len(rows),
        },
    )
    return {
        "ok": True,
        "company_id": cid,
        "fetched": len(rows),
        "inserted": inserted,
        "updated": updated,
        "skipped": skipped,
        "errors_sample": errors[:10],
        "conversys_integrated_excluded_count": len(integrated_ids) if integrated_ids is not None else 0,
    }
