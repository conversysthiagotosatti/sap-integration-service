"""
Tarefas Celery: sincronização periódica de Purchase Invoices (SAP ↔ disco/DB ↔ Conversys).
"""
from __future__ import annotations

import logging

from core.celery import app

logger = logging.getLogger(__name__)


@app.task(bind=True, ignore_result=True, name="integrations.purchase_invoices_fetch_sap")
def purchase_invoices_fetch_sap(self) -> dict:
    from integrations.periodic_purchase_invoices import run_sap_fetch_cycle

    return run_sap_fetch_cycle()


@app.task(bind=True, ignore_result=True, name="integrations.purchase_invoices_push_conversys")
def purchase_invoices_push_conversys(self) -> dict:
    from integrations.periodic_purchase_invoices import run_conversys_push_cycle

    return run_conversys_push_cycle()
