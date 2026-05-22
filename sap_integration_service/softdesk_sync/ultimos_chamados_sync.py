"""
Ciclo: ``RetornaUltimosChamadosCliente`` (Softdesk) → ``RetornaDossie`` → ``sync_chamado_from_dossie``.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db import connections
from django.utils import timezone

from softdesk_sync.chamados_por_cliente import codigo_para_dossie, sync_chamados_por_lista_dossie
from softdesk_sync.client import SoftdeskAPIClient
from softdesk_sync.exceptions import SoftdeskAPIError
from softdesk_sync.models import SoftdeskUltimosChamadosRun

logger = logging.getLogger(__name__)

_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_LOCK_KEY = "softdesk:ultimos_chamados:lock"
_LOCK_TTL = 600


def _chamado_endpoint_rel() -> str:
    return (getattr(settings, "SOFTDESK_DOSSIE_PATH", "api/api.php/chamado") or "api/api.php/chamado").strip().lstrip(
        "/"
    )


def _normalize_objeto_list(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    obj = data.get("objeto")
    if isinstance(obj, list):
        return [x for x in obj if isinstance(x, dict)]
    if isinstance(obj, dict):
        if obj.get("codigo") is not None or (str(obj.get("titulo") or "").strip()):
            return [obj]
        for key in ("chamados", "itens", "data", "results"):
            inner = obj.get(key)
            if isinstance(inner, list):
                return [x for x in inner if isinstance(x, dict)]
    return []


def fetch_ultimos_chamados_por_cliente(cliente_codigo: int) -> list[dict[str, Any]]:
    """GET ``.../chamado?RetornaUltimosChamadosCliente&cliente={codigo}``."""
    client = SoftdeskAPIClient()
    rel = _chamado_endpoint_rel()
    params: dict[str, Any] = {
        "RetornaUltimosChamadosCliente": "",
        "cliente": int(cliente_codigo),
    }
    data = client.request_json("GET", rel, params=params)
    return _normalize_objeto_list(data)


def resolve_cliente_helpdesk_id(
    *,
    softdesk_cliente_codigo: int,
    explicit: int | None = None,
) -> tuple[int | None, str, str | None]:
    """
    Retorna (cliente_helpdesk_id, origem, nome_opcional).
    origem: env | codigo_integracao | nao_encontrado | nao_configurado
    """
    if explicit is not None and int(explicit) > 0:
        return int(explicit), "env", None

    if "conversys" not in settings.DATABASES:
        return None, "nao_configurado", None

    tbl = (getattr(settings, "CONVERSYS_CLIENTE_HELPDESK_TABLE", "helpdesk_clientehelpdesk") or "").strip()
    if not tbl or not _TABLE_RE.match(tbl):
        return None, "nao_configurado", None

    conn = connections["conversys"]
    qn = conn.ops.quote_name
    cursor = conn.cursor()
    cursor.execute(
        f"""
        SELECT {qn("id")}, COALESCE({qn("nome_fantasia")}, {qn("razao_social")}, '')
        FROM {qn(tbl)}
        WHERE {qn("codigo_integracao")} = %s
        LIMIT 1
        """,
        [int(softdesk_cliente_codigo)],
    )
    row = cursor.fetchone()
    if row:
        return int(row[0]), "codigo_integracao", (str(row[1] or "").strip() or None)
    return None, "nao_encontrado", None


def ultimos_api_url(cliente_codigo: int) -> str:
    base = (getattr(settings, "SOFTDESK_BASE_URL", "") or getattr(settings, "SOFTDESK_DOSSIE_BASE_URL", "")).strip().rstrip(
        "/"
    )
    rel = _chamado_endpoint_rel()
    return f"{base}/{rel}?RetornaUltimosChamadosCliente&cliente={int(cliente_codigo)}"


def run_ultimos_chamados_sync(
    *,
    cliente_codigo: int | None = None,
    cliente_helpdesk_id: int | None = None,
    delay_ms: int | None = None,
    trigger: str = "manual",
) -> dict[str, Any]:
    """
    Um ciclo completo: lista últimos chamados do cliente na API Softdesk e integra cada um via dossiê.
    """
    if not cache.add(_LOCK_KEY, "1", timeout=_LOCK_TTL):
        return {
            "ok": False,
            "skipped": True,
            "detail": "Ciclo anterior ainda em execução (lock ativo).",
        }

    cod = cliente_codigo
    if cod is None:
        cod = int(getattr(settings, "SOFTDESK_ULTIMOS_CLIENTE_CODIGO", "0") or 0)
    if cod <= 0:
        cache.delete(_LOCK_KEY)
        return {"ok": False, "detail": "SOFTDESK_ULTIMOS_CLIENTE_CODIGO inválido ou não configurado."}

    explicit_chd = cliente_helpdesk_id
    if explicit_chd is None:
        raw = (getattr(settings, "SOFTDESK_ULTIMOS_CLIENTE_HELPDESK_ID", None) or "")
        if str(raw).strip().isdigit():
            explicit_chd = int(str(raw).strip())

    chd_id, chd_origem, chd_nome = resolve_cliente_helpdesk_id(
        softdesk_cliente_codigo=cod,
        explicit=explicit_chd,
    )

    if delay_ms is None:
        delay_ms = int(getattr(settings, "SOFTDESK_ULTIMOS_INTER_DOSSIE_DELAY_MS", "0"))

    run = SoftdeskUltimosChamadosRun.objects.create(
        trigger=trigger[:32],
        cliente_softdesk_codigo=cod,
        cliente_helpdesk_id=chd_id,
        cliente_helpdesk_origem=chd_origem[:32],
        api_url=ultimos_api_url(cod)[:512],
        status=SoftdeskUltimosChamadosRun.Status.RUNNING,
    )

    try:
        items = fetch_ultimos_chamados_por_cliente(cod)
    except SoftdeskAPIError as exc:
        run.status = SoftdeskUltimosChamadosRun.Status.ERROR
        run.api_error = str(exc)[:4000]
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "api_error", "finished_at", "updated_at"])
        cache.delete(_LOCK_KEY)
        logger.warning("softdesk.ultimos.api_error", extra={"cliente": cod, "error": str(exc)})
        return {
            "ok": False,
            "run_id": run.pk,
            "cliente_softdesk_codigo": cod,
            "cliente_helpdesk_id": chd_id,
            "detail": str(exc),
        }

    codigos: list[str] = []
    seen: set[str] = set()
    for item in items:
        c = codigo_para_dossie(item)
        if not c or c in seen:
            continue
        seen.add(c)
        codigos.append(c)

    sync_out = sync_chamados_por_lista_dossie(
        codigos,
        delay_ms=delay_ms,
        cliente_helpdesk_id=chd_id,
    )

    ok_count = int(sync_out.get("ok_count") or 0)
    err_count = int(sync_out.get("error_count") or 0)
    run.itens_api = len(items)
    run.chamados_unicos = len(codigos)
    run.ok_count = ok_count
    run.error_count = err_count
    run.results_json = json.dumps(sync_out.get("results") or [], ensure_ascii=False)[:500_000]
    run.finished_at = timezone.now()
    if err_count and ok_count:
        run.status = SoftdeskUltimosChamadosRun.Status.PARTIAL
    elif err_count:
        run.status = SoftdeskUltimosChamadosRun.Status.ERROR
    else:
        run.status = SoftdeskUltimosChamadosRun.Status.SUCCESS
    run.save()

    cache.delete(_LOCK_KEY)

    out: dict[str, Any] = {
        "ok": True,
        "run_id": run.pk,
        "cliente_softdesk_codigo": cod,
        "cliente_helpdesk_id": chd_id,
        "cliente_helpdesk_origem": chd_origem,
        "cliente_helpdesk_nome": chd_nome,
        "api_url": run.api_url,
        "itens_api": len(items),
        "chamados_unicos": len(codigos),
        "ok_count": ok_count,
        "error_count": err_count,
        "results": sync_out.get("results"),
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }
    return out
