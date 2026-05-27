"""
Integração por dossiê a partir de uma lista de códigos de chamado (Softdesk).

Aceita códigos separados por vírgula (ou JSON em lista). Remove duplicatas na entrada
(preserva a ordem do primeiro aparecimento). Opcionalmente ``cliente_helpdesk_id`` (PK
ClienteHelpdesk no Conversys) para gravar em cada chamado.

Para cada código: ``RetornaDossie`` + ``sync_chamado_from_dossie`` — no Conversys o chamado é localizado por
``codigo_helpdesk_api`` (atualização ou criação conforme configuração), evitando
duplicar linhas para o mesmo código.
"""
from __future__ import annotations

import logging
import time
from typing import Any

from softdesk_sync.dossie import fetch_dossie
from softdesk_sync.dossie_sync import sync_chamado_from_dossie

logger = logging.getLogger(__name__)


def codigo_para_dossie(item: dict[str, Any]) -> str:
    """Identificador para ``RetornaDossie``: prioriza ``id``, depois ``codigo``."""
    for key in ("id", "codigo"):
        v = item.get(key)
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return ""


def parse_codigos_chamados_lista(text: str) -> tuple[list[str], dict[str, int]]:
    """
    Separa por vírgula (e quebras de linha), ``strip``, ignora vazios e remove duplicatas
    preservando a ordem do primeiro token.
    """
    raw = (text or "").replace("\n", ",")
    tokens: list[str] = []
    for part in raw.split(","):
        p = str(part).strip()
        if p:
            tokens.append(p)
    seen: set[str] = set()
    unicos: list[str] = []
    for p in tokens:
        if p in seen:
            continue
        seen.add(p)
        unicos.append(p)
    stats = {
        "tokens": len(tokens),
        "unicos": len(unicos),
        "duplicados_ignorados": len(tokens) - len(unicos),
    }
    return unicos, stats


def codigos_from_chamados_payload(chamados_field: Any) -> tuple[list[str], dict[str, int]]:
    """Normaliza ``chamados`` do JSON: string CSV ou lista de strings/números."""
    if isinstance(chamados_field, list):
        tokens: list[str] = []
        for x in chamados_field:
            s = str(x).strip()
            if s:
                tokens.append(s)
        seen: set[str] = set()
        unicos: list[str] = []
        for p in tokens:
            if p in seen:
                continue
            seen.add(p)
            unicos.append(p)
        stats = {
            "tokens": len(tokens),
            "unicos": len(unicos),
            "duplicados_ignorados": len(tokens) - len(unicos),
        }
        return unicos, stats
    return parse_codigos_chamados_lista(str(chamados_field or ""))


def sync_chamados_por_lista_dossie(
    codigos: list[str],
    *,
    delay_ms: int = 0,
    cliente_helpdesk_id: int | None = None,
    cliente: str | int | None = None,
) -> dict[str, Any]:
    """
    Para cada código: ``fetch_dossie`` + ``sync_chamado_from_dossie``.

    ``delay_ms``: pausa entre chamadas (alinhado à UI / rate limit).
    """
    results: list[dict[str, Any]] = []
    ok_count = 0
    err_count = 0
    delay_s = max(0, delay_ms) / 1000.0

    for cod in codigos:
        if not cod:
            err_count += 1
            results.append({"codigo": "", "ok": False, "detail": "Código vazio."})
            continue
        try:
            dossie = fetch_dossie(cod, cliente=cliente)
            sync_result = sync_chamado_from_dossie(cod, dossie, cliente_helpdesk_id=cliente_helpdesk_id)
            ok = bool(sync_result.get("ok"))
            if ok:
                ok_count += 1
            else:
                err_count += 1
            results.append(
                {
                    "codigo": cod,
                    "ok": ok,
                    "detail": (sync_result.get("detail") or "")[:500],
                }
            )
        except RuntimeError as exc:
            err_count += 1
            results.append({"codigo": cod, "ok": False, "detail": str(exc)[:500]})
            logger.warning("softdesk.chamados_lista.dossie_failed", extra={"codigo": cod, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            err_count += 1
            results.append({"codigo": cod, "ok": False, "detail": str(exc)[:500]})
            logger.exception("softdesk.chamados_lista.row_failed", extra={"codigo": cod})

        if delay_s > 0:
            time.sleep(delay_s)

    return {
        "ok": True,
        "cliente_helpdesk_id": cliente_helpdesk_id,
        "chamados_processados": len(codigos),
        "ok_count": ok_count,
        "error_count": err_count,
        "results": results,
    }
