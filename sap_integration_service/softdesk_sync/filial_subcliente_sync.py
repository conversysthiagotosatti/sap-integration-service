"""
Resolve ``filial_id`` (helpdesk.Filial) e ``subcliente_id`` (clientes.Subcliente) a partir do dossiê
e do título do chamado (padrão ``CLIENTE - FILIAL - SUB...``).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings

_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_TITULO_SPLIT_RE = re.compile(r"\s*-\s*")


def _ci_key_map(d: dict[str, Any]) -> dict[str, str]:
    return {str(k).lower(): k for k in d if isinstance(k, str) and not str(k).startswith("_")}


def _ci_get(d: dict[str, Any], key: str) -> Any:
    m = _ci_key_map(d)
    ak = m.get(key.lower())
    return d.get(ak) if ak is not None else None


def _as_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, dict):
        for sub in ("nome", "descricao", "label", "titulo", "codigo", "codigo_integracao", "id"):
            if sub in v and v[sub] is not None:
                t = _as_text(v[sub])
                if t:
                    return t
        return ""
    return str(v).strip()


def _coerce_int_id(v: Any) -> int | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        return None


def _parse_titulo_filial_subcliente(titulo: str) -> tuple[str | None, str | None]:
    """Segundo segmento = filial; terceiro = subcliente (quando existir)."""
    t = (titulo or "").strip()
    if not t:
        return None, None
    parts = [p.strip() for p in _TITULO_SPLIT_RE.split(t) if p.strip()]
    if len(parts) < 2:
        return None, None
    filial = parts[1][:255] or None
    sub = (parts[2][:255] or None) if len(parts) >= 3 else None
    return filial, sub


def _extract_hints_from_inner(inner: dict[str, Any]) -> dict[str, Any]:
    filial_obj = _ci_get(inner, "filial")
    sub_obj = _ci_get(inner, "subcliente") or _ci_get(inner, "sub_cliente")

    filial_nome = ""
    filial_codigo = ""
    if isinstance(filial_obj, dict):
        filial_nome = _as_text(filial_obj)
        filial_codigo = (
            _as_text(_ci_get(filial_obj, "codigo_integracao"))
            or _as_text(_ci_get(filial_obj, "codigo"))
            or _as_text(_ci_get(filial_obj, "id"))
        )
    elif filial_obj is not None:
        filial_nome = _as_text(filial_obj)

    if not filial_nome:
        for key in ("filial_nome", "nome_filial", "unidade", "branch", "filialnome"):
            v = _ci_get(inner, key)
            if v:
                filial_nome = _as_text(v)
                break

    if not filial_codigo:
        for key in ("codigo_filial", "filial_codigo", "id_filial", "codigofilial"):
            v = _ci_get(inner, key)
            if v is not None:
                filial_codigo = _as_text(v)
                break

    sub_nome = ""
    sub_codigo = ""
    if isinstance(sub_obj, dict):
        sub_nome = _as_text(sub_obj)
        sub_codigo = (
            _as_text(_ci_get(sub_obj, "id_softdesk"))
            or _as_text(_ci_get(sub_obj, "codigo"))
            or _as_text(_ci_get(sub_obj, "id"))
        )
    elif sub_obj is not None:
        sub_nome = _as_text(sub_obj)

    if not sub_nome:
        for key in ("subcliente_nome", "nome_subcliente", "unidade_negocio"):
            v = _ci_get(inner, key)
            if v:
                sub_nome = _as_text(v)
                break

    filial_pk = _coerce_int_id(_ci_get(inner, "filial_id"))
    sub_pk = _coerce_int_id(_ci_get(inner, "subcliente_id"))

    return {
        "filial_nome": filial_nome or None,
        "filial_codigo": filial_codigo or None,
        "filial_pk_dossie": filial_pk,
        "subcliente_nome": sub_nome or None,
        "subcliente_codigo": sub_codigo or None,
        "subcliente_pk_dossie": sub_pk,
    }


@dataclass
class FilialSubclienteResolution:
    filial_id: int | None = None
    subcliente_id: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "filial_id": self.filial_id,
            "subcliente_id": self.subcliente_id,
            **self.detail,
        }


def _lookup_cliente_conversys_id(
    cursor: Any, qn: Any, chd_table: str, cliente_helpdesk_id: int
) -> int | None:
    cursor.execute(
        f"""
        SELECT {qn("cliente_conversys_id")}
        FROM {qn(chd_table)}
        WHERE {qn("id")} = %s
        LIMIT 1
        """,
        [cliente_helpdesk_id],
    )
    row = cursor.fetchone()
    if not row or row[0] is None:
        return None
    return _coerce_int_id(row[0])


def _lookup_filial_id(
    cursor: Any,
    qn: Any,
    filial_tbl: str,
    *,
    cliente_helpdesk_id: int,
    nome: str | None,
    codigo: str | None,
    pk_hint: int | None,
) -> tuple[int | None, str]:
    if pk_hint is not None:
        cursor.execute(
            f"""
            SELECT {qn("id")} FROM {qn(filial_tbl)}
            WHERE {qn("id")} = %s AND {qn("cliente_id")} = %s
            LIMIT 1
            """,
            [pk_hint, cliente_helpdesk_id],
        )
        row = cursor.fetchone()
        if row:
            return int(row[0]), "filial_por_pk_dossie"

    codigo_n = (codigo or "").strip()
    if codigo_n:
        cursor.execute(
            f"""
            SELECT {qn("id")} FROM {qn(filial_tbl)}
            WHERE {qn("cliente_id")} = %s
              AND {qn("codigo_integracao")} = %s
            LIMIT 1
            """,
            [cliente_helpdesk_id, codigo_n[:64]],
        )
        row = cursor.fetchone()
        if row:
            return int(row[0]), "filial_por_codigo_integracao"

    nome_n = (nome or "").strip()
    if not nome_n:
        return None, "filial_sem_nome_ou_codigo"

    cursor.execute(
        f"""
        SELECT {qn("id")} FROM {qn(filial_tbl)}
        WHERE {qn("cliente_id")} = %s
          AND UPPER(TRIM({qn("nome")})) = UPPER(TRIM(%s))
        LIMIT 1
        """,
        [cliente_helpdesk_id, nome_n],
    )
    row = cursor.fetchone()
    if row:
        return int(row[0]), "filial_por_nome_exato"

    cursor.execute(
        f"""
        SELECT {qn("id")} FROM {qn(filial_tbl)}
        WHERE {qn("cliente_id")} = %s
          AND {qn("nome")} ILIKE %s
        ORDER BY LENGTH({qn("nome")}) ASC
        LIMIT 1
        """,
        [cliente_helpdesk_id, nome_n],
    )
    row = cursor.fetchone()
    if row:
        return int(row[0]), "filial_por_nome_ilike"

    return None, "filial_nao_encontrada"


def _lookup_subcliente_id(
    cursor: Any,
    qn: Any,
    sub_tbl: str,
    *,
    cliente_conversys_id: int,
    nome: str | None,
    codigo: str | None,
    pk_hint: int | None,
) -> tuple[int | None, str]:
    if pk_hint is not None:
        cursor.execute(
            f"""
            SELECT {qn("id")} FROM {qn(sub_tbl)}
            WHERE {qn("id")} = %s AND {qn("cliente_id")} = %s
            LIMIT 1
            """,
            [pk_hint, cliente_conversys_id],
        )
        row = cursor.fetchone()
        if row:
            return int(row[0]), "subcliente_por_pk_dossie"

    codigo_n = (codigo or "").strip()
    if codigo_n:
        cursor.execute(
            f"""
            SELECT {qn("id")} FROM {qn(sub_tbl)}
            WHERE {qn("cliente_id")} = %s
              AND CAST({qn("id_softdesk")} AS TEXT) = %s
            LIMIT 1
            """,
            [cliente_conversys_id, codigo_n[:64]],
        )
        row = cursor.fetchone()
        if row:
            return int(row[0]), "subcliente_por_id_softdesk"

    nome_n = (nome or "").strip()
    if not nome_n:
        return None, "subcliente_sem_nome_ou_codigo"

    cursor.execute(
        f"""
        SELECT {qn("id")} FROM {qn(sub_tbl)}
        WHERE {qn("cliente_id")} = %s
          AND COALESCE({qn("ativo")}, TRUE) = TRUE
          AND UPPER(TRIM({qn("nome")})) = UPPER(TRIM(%s))
        LIMIT 1
        """,
        [cliente_conversys_id, nome_n],
    )
    row = cursor.fetchone()
    if row:
        return int(row[0]), "subcliente_por_nome_exato"

    cursor.execute(
        f"""
        SELECT {qn("id")} FROM {qn(sub_tbl)}
        WHERE {qn("cliente_id")} = %s
          AND COALESCE({qn("ativo")}, TRUE) = TRUE
          AND {qn("nome")} ILIKE %s
        ORDER BY LENGTH({qn("nome")}) ASC
        LIMIT 1
        """,
        [cliente_conversys_id, nome_n],
    )
    row = cursor.fetchone()
    if row:
        return int(row[0]), "subcliente_por_nome_ilike"

    return None, "subcliente_nao_encontrado"


def resolve_filial_subcliente(
    *,
    cursor: Any,
    qn: Any,
    inner: dict[str, Any],
    titulo: str | None,
    cliente_helpdesk_id: int | None,
) -> FilialSubclienteResolution:
    """
    Retorna IDs para gravar em ``helpdesk_chamado.filial_id`` e ``subcliente_id``.
    Requer ``cliente_helpdesk_id`` para escopo de filial e ``cliente_conversys_id`` para subcliente.
    """
    empty = FilialSubclienteResolution(detail={"enabled": False, "motivo": "desabilitado"})
    if not getattr(settings, "DOSSIE_SYNC_FILIAL_SUBCLIENTE_ENABLED", True):
        empty.detail["motivo"] = "DOSSIE_SYNC_FILIAL_SUBCLIENTE_ENABLED=false"
        return empty

    if cliente_helpdesk_id is None or int(cliente_helpdesk_id) <= 0:
        empty.detail["motivo"] = "cliente_helpdesk_id_ausente"
        return empty

    chd_tbl = (getattr(settings, "CONVERSYS_CLIENTE_HELPDESK_TABLE", "helpdesk_clientehelpdesk") or "").strip()
    filial_tbl = (getattr(settings, "CONVERSYS_FILIAL_TABLE", "helpdesk_filial") or "").strip()
    sub_tbl = (getattr(settings, "CONVERSYS_SUBCLIENTE_TABLE", "clientes_subcliente") or "").strip()
    for name, tbl in (("cliente_helpdesk", chd_tbl), ("filial", filial_tbl), ("subcliente", sub_tbl)):
        if not tbl or not _TABLE_RE.match(tbl):
            return FilialSubclienteResolution(
                detail={"motivo": f"tabela_{name}_invalida", "tabela": tbl},
            )

    chd_id = int(cliente_helpdesk_id)
    hints = _extract_hints_from_inner(inner)
    titulo_filial, titulo_sub = None, None
    if getattr(settings, "DOSSIE_SYNC_PARSE_TITULO_FILIAL", True):
        titulo_filial, titulo_sub = _parse_titulo_filial_subcliente(titulo or "")

    filial_nome = hints["filial_nome"] or titulo_filial
    subcliente_nome = hints["subcliente_nome"] or titulo_sub
    filial_codigo = hints["filial_codigo"]
    subcliente_codigo = hints["subcliente_codigo"]

    cliente_conv = _lookup_cliente_conversys_id(cursor, qn, chd_tbl, chd_id)
    detail: dict[str, Any] = {
        "enabled": True,
        "cliente_helpdesk_id": chd_id,
        "cliente_conversys_id": cliente_conv,
        "filial_nome_hint": filial_nome,
        "subcliente_nome_hint": subcliente_nome,
        "filial_codigo_hint": filial_codigo,
        "subcliente_codigo_hint": subcliente_codigo,
        "titulo_parse": {"filial": titulo_filial, "subcliente": titulo_sub},
        "dossie_hints": hints,
    }

    filial_id, filial_motivo = _lookup_filial_id(
        cursor,
        qn,
        filial_tbl,
        cliente_helpdesk_id=chd_id,
        nome=filial_nome,
        codigo=filial_codigo,
        pk_hint=hints["filial_pk_dossie"],
    )
    detail["filial_lookup"] = filial_motivo

    subcliente_id: int | None = None
    sub_motivo = "subcliente_sem_cliente_conversys"
    if cliente_conv is not None:
        subcliente_id, sub_motivo = _lookup_subcliente_id(
            cursor,
            qn,
            sub_tbl,
            cliente_conversys_id=cliente_conv,
            nome=subcliente_nome,
            codigo=subcliente_codigo,
            pk_hint=hints["subcliente_pk_dossie"],
        )
        if subcliente_id is None and filial_nome and filial_nome != subcliente_nome:
            subcliente_id, sub_motivo = _lookup_subcliente_id(
                cursor,
                qn,
                sub_tbl,
                cliente_conversys_id=cliente_conv,
                nome=filial_nome,
                codigo=None,
                pk_hint=None,
            )
            if subcliente_id is not None:
                sub_motivo = "subcliente_por_nome_filial"
    detail["subcliente_lookup"] = sub_motivo

    if filial_id is None and subcliente_nome:
        filial_id, filial_motivo = _lookup_filial_id(
            cursor,
            qn,
            filial_tbl,
            cliente_helpdesk_id=chd_id,
            nome=subcliente_nome,
            codigo=None,
            pk_hint=None,
        )
        detail["filial_lookup_fallback"] = filial_motivo

    return FilialSubclienteResolution(
        filial_id=filial_id,
        subcliente_id=subcliente_id,
        detail=detail,
    )
