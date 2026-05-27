"""
Após ``RetornaDossie``, relaciona o JSON ao chamado no PostgreSQL do Conversys
(``historico_clientes``) e aplica UPDATE + linhas em ``helpdesk_chamadohistorico``.

Se não existir linha com o ``codigo_helpdesk_api`` do dossiê, pode **criar** o chamado
(``DOSSIE_SYNC_CREATE_CHAMADO`` + ``DOSSIE_SYNC_DEFAULT_SOLICITANTE_ID``;
``email_externo_id`` com ``DOSSIE_SYNC_EMAIL_EXTERNO_ID`` ou valor sintético;
``email_registro_json`` com ``DOSSIE_SYNC_EMAIL_REGISTRO_JSON`` ou ``{}``;
coluna de cliente com ``DOSSIE_SYNC_CLIENTE_HELPDESK_ID_COLUMN`` / parâmetro ``cliente_helpdesk_id`` — ver ``core.settings``).
Atualiza ``filial_id`` e ``subcliente_id`` quando resolvidos (dossiê + parse do título; ver ``filial_subcliente_sync``).

O campo ``status`` do JSON é resolvido para o **id** da tabela de configuração de status
(``CONVERSYS_STATUS_CHAMADO_CONFIG_TABLE``), casando com ``codigo_integracao``, e esse id
é gravado na coluna física do chamado (padrão ``status_id`` — ver ``SOFTDESK_CHAMADO_STATUS_FIELD``).
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from django.conf import settings
from django.db import connections, transaction
from django.db.utils import IntegrityError
from django.utils import timezone

from softdesk_sync.atividades_sync import persist_atividades_from_dossie
from softdesk_sync.filial_subcliente_sync import resolve_filial_subcliente

logger = logging.getLogger(__name__)

_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def _as_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, dict):
        for sub in ("nome", "descricao", "label", "titulo", "codigo", "id"):
            if sub in v and v[sub] is not None:
                return _as_text(v[sub])
        return ""
    return str(v).strip()


def _strip_meta(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if isinstance(k, str) and not k.startswith("_")}


def _ci_key_map(d: dict[str, Any]) -> dict[str, str]:
    return {str(k).lower(): k for k in d if isinstance(k, str) and not str(k).startswith("_")}


def _ci_get(d: dict[str, Any], key: str) -> Any:
    m = _ci_key_map(d)
    ak = m.get(key.lower())
    return d.get(ak) if ak is not None else None


def _dict_has_ticket_signals(x: dict[str, Any]) -> bool:
    """Campos comuns do chamado no Soft4 / Conversys (inclui camelCase por chave normalizada)."""
    if not isinstance(x, dict) or not x:
        return False
    key_lower_to_orig = _ci_key_map(x)
    lower_keys = set(key_lower_to_orig.keys())
    wanted = {
        "titulo",
        "assunto",
        "status",
        "id",
        "codigo",
        "numero",
        "nr_chamado",
        "nrchamado",
        "descricao",
        "detalhes",
        "mensagem",
        "observacao",
        "codigo_helpdesk_api",
        "codigohelpdeskapi",
        "softdesk_id",
        "softdeskid",
        "prioridade",
        "categoria",
        "cliente",
        "solicitante",
    }
    if lower_keys & wanted:
        return True
    for act in ("atividades", "listaatividades", "historicoatividades"):
        orig = key_lower_to_orig.get(act)
        if orig and isinstance(x.get(orig), list):
            return True
    return False


def _default_chamado_branch_keys() -> list[str]:
    return [
        "chamado",
        "data",
        "dados",
        "objeto",
        "ticket",
        "registro",
        "item",
        "retorno",
        "resultado",
        "response",
        "payload",
        "content",
        "result",
        "consulta",
        "dossie",
        "informacoes",
        "informações",
        "dadosChamado",
        "dados_chamado",
        "dadoschamado",
        "chamadoSoftdesk",
        "chamadosoftdesk",
    ]


def _chamado_branch_keys_from_settings() -> list[str]:
    raw = getattr(settings, "DOSSIE_CHAMADO_BRANCH_KEYS", "") or ""
    if not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except json.JSONDecodeError:
        logger.warning("DOSSIE_CHAMADO_BRANCH_KEYS inválido; ignorando.")
    return []


def _deep_find_ticket_dict(
    root: dict[str, Any], *, max_depth: int = 7, max_nodes: int = 400
) -> tuple[dict[str, Any], str]:
    """BFS: primeiro dict que pareça chamado (ou contenha lista de atividades)."""
    from collections import deque

    seen: set[int] = set()
    q: deque[tuple[dict[str, Any], str, int]] = deque()
    q.append((root, "", 0))

    while q and len(seen) < max_nodes:
        node, path, depth = q.popleft()
        i = id(node)
        if i in seen:
            continue
        seen.add(i)
        if _dict_has_ticket_signals(node):
            label = path if path else "(profundidade)"
            return _strip_meta(node), label
        if depth >= max_depth:
            continue

        for k, v in node.items():
            if not isinstance(k, str) or k.startswith("_"):
                continue
            child_path = f"{path}.{k}" if path else k
            if isinstance(v, dict):
                q.append((v, child_path, depth + 1))
            elif isinstance(v, list):
                for idx, el in enumerate(v[:50]):
                    if isinstance(el, dict):
                        q.append((el, f"{child_path}[{idx}]", depth + 1))
    return {}, ""


def _primary_ticket_dict(d: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """
    Retorna (dict interno, nome do ramo usado).

    Aceita wrappers (``retorno``, ``resultado``, …), chaves em qualquer capitalização,
    listas ``chamados: [ {{...}} ]`` e busca em profundidade quando o layout não é plano.
    """
    d0 = _strip_meta(d)
    if not d0:
        return {}, ""

    branch_try = _chamado_branch_keys_from_settings() + _default_chamado_branch_keys()
    seen_branches: set[str] = set()
    ordered_branches: list[str] = []
    for bk in branch_try:
        low = bk.lower()
        if low not in seen_branches:
            seen_branches.add(low)
            ordered_branches.append(bk)

    for key in ordered_branches:
        v = _ci_get(d0, key)
        if isinstance(v, dict):
            inner = _strip_meta(v)
            if _dict_has_ticket_signals(inner):
                actual = _ci_key_map(d0).get(key.lower(), key)
                return inner, actual
        if isinstance(v, list):
            for idx, el in enumerate(v):
                if isinstance(el, dict):
                    inner = _strip_meta(el)
                    if _dict_has_ticket_signals(inner):
                        actual = _ci_key_map(d0).get(key.lower(), key)
                        return inner, f"{actual}[{idx}]"

    if _dict_has_ticket_signals(d0):
        return d0, "(raiz)"

    inner, path = _deep_find_ticket_dict(d0)
    if inner:
        return inner, path

    return {}, ""


def _pick_titulo(inner: dict[str, Any]) -> str | None:
    for k in ("titulo", "assunto", "subject", "nome"):
        s = _as_text(inner.get(k))
        if s:
            return s[:255]
    return None


def _pick_descricao(inner: dict[str, Any]) -> str | None:
    for k in ("descricao", "detalhes", "mensagem", "observacao", "texto"):
        s = _as_text(inner.get(k))
        if s:
            return s
    return None


def _needles_from_status_payload(val: Any) -> list[str]:
    """
    Valores a casar com ``codigo_integracao`` (ordem: códigos numéricos primeiro, depois textos).

    Aceita objeto Soft4 típico: ``{"codigo": 1, "descricao": "Em atendimento"}``.
    """
    seen: set[str] = set()
    ordered: list[str] = []

    def add(s: str) -> None:
        t = (s or "").strip()
        if not t or t in seen:
            return
        seen.add(t)
        ordered.append(t)

    if isinstance(val, dict):
        dm = {str(k).lower(): k for k in val if isinstance(k, str)}
        for lk in (
            "codigo",
            "id",
            "codigointegracao",
            "codigo_integracao",
            "numerostatus",
            "numero",
        ):
            orig = dm.get(lk)
            if orig is None:
                continue
            v = val.get(orig)
            if v is None or isinstance(v, (dict, list)):
                continue
            add(str(v).strip())
        for lk2 in ("descricao", "nome", "label", "titulo", "denominacao", "descricao_status"):
            orig = dm.get(lk2)
            if orig is None:
                continue
            s = _as_text(val.get(orig))
            if s:
                add(s)
    else:
        s = _as_text(val)
        if s:
            add(s)
    return ordered


def _status_integration_needles(inner: dict[str, Any]) -> list[str]:
    """Lista ordenada de candidatos a ``codigo_integracao`` a partir do bloco de status do JSON."""
    ordered: list[str] = []
    seen: set[str] = set()
    m = _ci_key_map(inner)
    for alias in (
        "status",
        "statuschamado",
        "status_chamado",
        "situacao",
        "estado",
        "state",
        "codigostatus",
        "codigo_status",
    ):
        orig = m.get(alias)
        if orig is None:
            continue
        val = inner.get(orig)
        for n in _needles_from_status_payload(val):
            if n not in seen:
                seen.add(n)
                ordered.append(n)
    return ordered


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


def _lookup_status_chamado_config_id(
    cursor: Any, qn: Any, cfg_table: str, status_raw: str
) -> tuple[int | None, str]:
    """
    ``SELECT id`` na tabela de status (ex.: ``helpdesk_statuschamadoconfig``)
    onde ``codigo_integracao`` = texto vindo do JSON (trim; segunda tentativa case-insensitive).
    """
    needle = (status_raw or "").strip()
    if not needle:
        return None, "status_json_vazio"
    if not _TABLE_RE.match(cfg_table):
        return None, "tabela_config_invalida"

    col_ci = qn("codigo_integracao")
    col_id = qn("id")
    tbl = qn(cfg_table)

    for use_lower in (False, True):
        if not use_lower:
            where = f"TRIM(CAST({col_ci} AS TEXT)) = TRIM(%s)"
        else:
            where = f"LOWER(TRIM(CAST({col_ci} AS TEXT))) = LOWER(TRIM(%s))"
        cursor.execute(
            f"SELECT {col_id} FROM {tbl} WHERE {where} LIMIT 2",
            [needle],
        )
        rows = cursor.fetchall()
        if len(rows) == 1:
            rid = _coerce_int_id(rows[0][0])
            return rid, "ok_ci" if use_lower else "ok"
        if len(rows) > 1:
            rid = _coerce_int_id(rows[0][0])
            logger.warning(
                "dossie_sync.status_config_duplicado",
                extra={"cfg_table": cfg_table, "needle": needle, "qtd": len(rows)},
            )
            return rid, "multiplo_uso_primeiro"
    return None, "sem_match_codigo_integracao"


def _lookup_status_chamado_config_first_match(
    cursor: Any, qn: Any, cfg_table: str, needles: list[str]
) -> tuple[int | None, str, str | None]:
    """Tenta cada needle até encontrar um ``id`` na tabela de config."""
    if not needles:
        return None, "status_json_vazio", None
    if not _TABLE_RE.match(cfg_table):
        return None, "tabela_config_invalida", None
    last_detail = "sem_match_codigo_integracao"
    for needle in needles:
        rid, detail = _lookup_status_chamado_config_id(cursor, qn, cfg_table, needle)
        last_detail = detail
        if rid is not None:
            return rid, f"{detail} (codigo_integracao≈{needle!r})", needle
    return None, f"{last_detail} tentativas={needles!r}", None


def _pick_softdesk_id(inner: dict[str, Any]) -> tuple[int | None, str]:
    for k in ("id", "codigo", "numero", "nr_chamado"):
        v = inner.get(k)
        if v is None:
            continue
        try:
            return int(str(v).strip()), f"{k}={v!r}"
        except ValueError:
            continue
    return None, ""


def _dossie_is_error_response(dossie: dict[str, Any]) -> bool:
    if dossie.get("_error") or dossie.get("_raw_body") or dossie.get("_empty_body"):
        return True
    st = dossie.get("_http_status")
    if isinstance(st, int) and st >= 400:
        return True
    return False


def _base_result(
    *,
    ok: bool,
    steps: list[dict[str, Any]],
    detail: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": ok, "steps": steps, "finished_at": timezone.now().isoformat()}
    if detail:
        out["detail"] = detail
    out.update(extra)
    return out


def sync_chamado_from_dossie(
    codigo_helpdesk_api: str,
    dossie: dict[str, Any],
    *,
    cliente_helpdesk_id: int | None = None,
) -> dict[str, Any]:
    """
    Localiza ``helpdesk_chamado`` por ``codigo_helpdesk_api``, aplica mudanças vindas do dossiê
    e grava ``helpdesk_chamadohistorico``. O status do dossiê vira FK via tabela de config.

    Se não houver linha e ``DOSSIE_SYNC_CREATE_CHAMADO`` estiver ativo, insere um novo chamado
    (requer ``DOSSIE_SYNC_DEFAULT_SOLICITANTE_ID``).

    Se ``cliente_helpdesk_id`` for informado (PK em ``helpdesk_clientehelpdesk``), grava/atualiza a coluna
    configurada em ``DOSSIE_SYNC_CLIENTE_HELPDESK_ID_COLUMN`` (padrão ``cliente_helpdesk_id``).

    Retorno inclui ``steps`` (fases), ``dossie_extraction``, ``field_comparisons``, ``database``.
    """
    steps: list[dict[str, Any]] = []

    def step(phase: str, message: str, **kw: Any) -> None:
        entry: dict[str, Any] = {"phase": phase, "message": message}
        if kw:
            entry["data"] = kw
        steps.append(entry)

    codigo = (codigo_helpdesk_api or "").strip()
    if not codigo:
        return _base_result(ok=False, steps=steps, detail="codigo_helpdesk_api vazio.")

    chd_col = (getattr(settings, "DOSSIE_SYNC_CLIENTE_HELPDESK_ID_COLUMN", "cliente_helpdesk_id") or "cliente_helpdesk_id").strip()
    if not _TABLE_RE.match(chd_col):
        return _base_result(
            ok=False,
            steps=steps,
            detail="DOSSIE_SYNC_CLIENTE_HELPDESK_ID_COLUMN inválido (apenas letras, números e _).",
        )

    cliente_helpdesk_id_norm: int | None = None
    if cliente_helpdesk_id is not None:
        try:
            v = int(cliente_helpdesk_id)
        except (TypeError, ValueError):
            return _base_result(
                ok=False,
                steps=steps,
                detail="cliente_helpdesk_id inválido (use inteiro).",
            )
        if v <= 0:
            return _base_result(
                ok=False,
                steps=steps,
                detail="cliente_helpdesk_id deve ser um inteiro positivo.",
            )
        cliente_helpdesk_id_norm = v

    step("1_entrada", "Início da sincronização", codigo_helpdesk_api=codigo, cliente_helpdesk_id=cliente_helpdesk_id_norm)

    if "conversys" not in settings.DATABASES:
        return _base_result(
            ok=False,
            steps=steps,
            detail="Banco Conversys não configurado (CONVERSYS_POSTGRES_DB).",
        )

    meta_keys = [k for k in dossie if isinstance(k, str) and k.startswith("_")]
    step("2_resposta_dossie", "Metadados da resposta HTTP", keys=meta_keys)

    if _dossie_is_error_response(dossie):
        http_status = dossie.get("_http_status")
        raw_error = dossie.get("_error") or dossie.get("_raw_body") or ""
        detail = "Resposta do dossiê indica erro ou corpo inválido; nada foi gravado."
        if http_status:
            detail = f"RetornaDossie HTTP {http_status}; nada foi gravado."
            if raw_error:
                detail = f"{detail} {str(raw_error)[:500]}"
        return _base_result(
            ok=False,
            steps=steps,
            detail=detail,
            dossie_error_keys=[k for k in ("_error", "_raw_body", "_empty_body", "_http_status") if k in dossie],
        )

    chamado_tbl = (getattr(settings, "CONVERSYS_CHAMADOS_TABLE", "helpdesk_chamado") or "").strip()
    hist_tbl = (getattr(settings, "CONVERSYS_CHAMADO_HISTORICO_TABLE", "helpdesk_chamadohistorico") or "").strip()
    status_col = (getattr(settings, "SOFTDESK_CHAMADO_STATUS_FIELD", "status_id") or "status_id").strip()
    cfg_tbl = (
        getattr(settings, "CONVERSYS_STATUS_CHAMADO_CONFIG_TABLE", "helpdesk_statuschamadoconfig") or ""
    ).strip()
    if not _TABLE_RE.match(chamado_tbl) or not _TABLE_RE.match(hist_tbl):
        return _base_result(ok=False, steps=steps, detail="Nome de tabela inválido.")
    if not _TABLE_RE.match(status_col):
        return _base_result(
            ok=False,
            steps=steps,
            detail="SOFTDESK_CHAMADO_STATUS_FIELD inválido (apenas letras, números e _).",
        )
    if cfg_tbl and not _TABLE_RE.match(cfg_tbl):
        return _base_result(
            ok=False,
            steps=steps,
            detail="CONVERSYS_STATUS_CHAMADO_CONFIG_TABLE inválido (apenas letras, números e _).",
        )

    step(
        "3_tabelas",
        "Tabelas alvo",
        chamado=chamado_tbl,
        historico=hist_tbl,
        chamado_status_col=status_col,
        cliente_helpdesk_col=chd_col,
        status_config=cfg_tbl or "(desligado — sem resolução de status por codigo_integracao)",
    )

    inner, branch = _primary_ticket_dict(dossie)
    root_keys = list(_strip_meta(dossie).keys())[:40]
    step("4_parse_json", "Extração do objeto de chamado no JSON", branch=branch or "(nenhum)", root_keys=root_keys)

    if not inner:
        step(
            "4b_parse_json_ajuda",
            "Nenhum dict com campos típicos de chamado; confira a estrutura ou DOSSIE_CHAMADO_BRANCH_KEYS",
            root_keys_amostra=root_keys,
            dica_env="DOSSIE_CHAMADO_BRANCH_KEYS (JSON array de chaves na raiz, ex.: [\"retorno\",\"dados\"])",
        )
        return _base_result(
            ok=False,
            steps=steps,
            detail=(
                "JSON do dossiê sem objeto de chamado reconhecível. "
                "Se o chamado estiver aninhado, defina DOSSIE_CHAMADO_BRANCH_KEYS com o nome da chave "
                "que contém o objeto (ex.: [\"retorno\"])."
            ),
        )

    novo_titulo = _pick_titulo(inner)
    nova_desc = _pick_descricao(inner)
    status_needles = _status_integration_needles(inner)
    status_raw = status_needles[0] if status_needles else ""
    novo_sid, sid_source = _pick_softdesk_id(inner)

    extraction: dict[str, Any] = {
        "branch": branch,
        "titulo": novo_titulo,
        "descricao_len": len(nova_desc) if nova_desc else 0,
        "descricao_preview": (nova_desc[:200] + "…") if nova_desc and len(nova_desc) > 200 else nova_desc,
        "status_raw": status_raw or None,
        "status_needles": status_needles,
        "status_config_id": None,
        "status_lookup_detail": None,
        "status_config_table": cfg_tbl or None,
        "softdesk_id": novo_sid,
        "softdesk_id_source": sid_source or None,
        "cliente_helpdesk_id_alvo": cliente_helpdesk_id_norm,
    }
    step(
        "5_campos_extraidos",
        "Valores interpretados para o chamado (status: string ou objeto codigo/descricao)",
        **extraction,
    )

    comparisons: list[dict[str, Any]] = []

    conn = connections["conversys"]
    qn = conn.ops.quote_name

    try:
        with transaction.atomic(using="conversys"):
            with conn.cursor() as cursor:
                novo_status_id: int | None = None
                status_lookup_detail = ""
                matched_needle: str | None = None
                if status_needles and cfg_tbl:
                    novo_status_id, status_lookup_detail, matched_needle = (
                        _lookup_status_chamado_config_first_match(cursor, qn, cfg_tbl, status_needles)
                    )
                elif status_needles and not cfg_tbl:
                    status_lookup_detail = "tabela_status_config_vazia"
                extraction["status_config_id"] = novo_status_id
                extraction["status_lookup_detail"] = status_lookup_detail
                extraction["status_matched_needle"] = matched_needle
                step(
                    "6_status_config",
                    "Status do JSON → id em tabela de config (codigo_integracao)",
                    status_needles=status_needles,
                    status_id=novo_status_id,
                    needle_usado=matched_needle,
                    detalhe=status_lookup_detail,
                    tabela=cfg_tbl or None,
                )

                if cliente_helpdesk_id_norm is not None:
                    ch_tbl = (getattr(settings, "CONVERSYS_CLIENTE_HELPDESK_TABLE", "helpdesk_clientehelpdesk") or "").strip()
                    if ch_tbl and _TABLE_RE.match(ch_tbl):
                        cursor.execute(
                            f"SELECT 1 FROM {qn(ch_tbl)} WHERE {qn('id')} = %s LIMIT 1",
                            [cliente_helpdesk_id_norm],
                        )
                        if not cursor.fetchone():
                            return _base_result(
                                ok=False,
                                steps=steps,
                                detail=(
                                    f"cliente_helpdesk_id={cliente_helpdesk_id_norm} não existe na tabela {ch_tbl!r}."
                                ),
                            )
                    step(
                        "6b_cliente_helpdesk",
                        "Cliente helpdesk informado na integração",
                        cliente_helpdesk_id=cliente_helpdesk_id_norm,
                        tabela_validacao=ch_tbl or None,
                    )

                fs_res = resolve_filial_subcliente(
                    cursor=cursor,
                    qn=qn,
                    inner=inner,
                    titulo=novo_titulo,
                    cliente_helpdesk_id=cliente_helpdesk_id_norm,
                )
                novo_filial_id = fs_res.filial_id
                novo_subcliente_id = fs_res.subcliente_id
                extraction["filial_id"] = novo_filial_id
                extraction["subcliente_id"] = novo_subcliente_id
                extraction["filial_subcliente"] = fs_res.as_dict()
                step(
                    "6c_filial_subcliente",
                    "Filial e subcliente (dossiê / título → FK no chamado)",
                    filial_id=novo_filial_id,
                    subcliente_id=novo_subcliente_id,
                    **{k: v for k, v in fs_res.detail.items() if k != "dossie_hints"},
                )

                step(
                    "6_sql_select",
                    "SELECT no PostgreSQL (Conversys)",
                    sql=f"FROM {chamado_tbl} WHERE codigo_helpdesk_api = %s",
                )
                cursor.execute(
                    f"""
                    SELECT {qn("id")}, {qn("titulo")}, {qn("descricao")}, {qn(status_col)},
                           {qn("softdesk_id")}, {qn("integrado_softdesk")}, {qn("integracao_status")},
                           {qn(chd_col)}, {qn("filial_id")}, {qn("subcliente_id")}
                    FROM {qn(chamado_tbl)}
                    WHERE {qn("codigo_helpdesk_api")} = %s
                    LIMIT 1
                    """,
                    [codigo],
                )
                row = cursor.fetchone()
                if not row:
                    if not getattr(settings, "DOSSIE_SYNC_CREATE_CHAMADO", True):
                        return _base_result(
                            ok=False,
                            steps=steps,
                            detail=f"Nenhum registro em {chamado_tbl} com codigo_helpdesk_api={codigo!r}.",
                        )
                    sol_id = getattr(settings, "DOSSIE_SYNC_DEFAULT_SOLICITANTE_ID", None)
                    if not sol_id or int(sol_id) <= 0:
                        return _base_result(
                            ok=False,
                            steps=steps,
                            detail=(
                                f"Nenhum registro com codigo_helpdesk_api={codigo!r}. "
                                "Defina DOSSIE_SYNC_DEFAULT_SOLICITANTE_ID (PK do usuário solicitante no Conversys, "
                                "ex.: auth_user.id) para criar o chamado automaticamente, ou defina "
                                "DOSSIE_SYNC_CREATE_CHAMADO=false para manter apenas atualização."
                            ),
                        )
                    user_tbl = (getattr(settings, "CONVERSYS_USER_TABLE", "auth_user") or "auth_user").strip()
                    if not _TABLE_RE.match(user_tbl):
                        return _base_result(
                            ok=False,
                            steps=steps,
                            detail="CONVERSYS_USER_TABLE inválido para validar solicitante.",
                        )
                    cursor.execute(
                        f"SELECT 1 FROM {qn(user_tbl)} WHERE {qn('id')} = %s LIMIT 1",
                        [int(sol_id)],
                    )
                    if not cursor.fetchone():
                        return _base_result(
                            ok=False,
                            steps=steps,
                            detail=(
                                f"DOSSIE_SYNC_DEFAULT_SOLICITANTE_ID={sol_id} não existe na tabela {user_tbl!r}."
                            ),
                        )

                    default_sid = int(getattr(settings, "DOSSIE_SYNC_DEFAULT_STATUS_ID", 1))
                    ins_status_id = novo_status_id if novo_status_id is not None else default_sid
                    titulo_ins = (novo_titulo or f"Chamado Softdesk {codigo}")[:255]
                    desc_ins = (nova_desc or f"Sincronizado do Softdesk (código API {codigo}).") or "."
                    prior = str(getattr(settings, "DOSSIE_SYNC_DEFAULT_PRIORIDADE", "MEDIA"))[:20]
                    sla_h = int(getattr(settings, "DOSSIE_SYNC_DEFAULT_SLA_HORAS", 48))
                    cod_api = codigo[:64]
                    email_ext = (getattr(settings, "DOSSIE_SYNC_EMAIL_EXTERNO_ID", None) or "").strip()
                    if not email_ext:
                        email_ext = f"softdesk-dossie:{cod_api}"[:512]
                    else:
                        email_ext = email_ext[:512]
                    email_reg_json = (getattr(settings, "DOSSIE_SYNC_EMAIL_REGISTRO_JSON", "") or "").strip() or "{}"
                    if len(email_reg_json) > 262144:
                        email_reg_json = email_reg_json[:262144]
                    sid_ins = novo_sid
                    ci_ins: int | None = None
                    if novo_sid is not None:
                        ci_ins = int(novo_sid)
                    elif codigo.isdigit():
                        ci_ins = int(codigo)
                    now_ts = timezone.now()
                    step(
                        "6c_insert_chamado",
                        "INSERT em helpdesk_chamado (sem linha com codigo_helpdesk_api)",
                        solicitante_id=int(sol_id),
                        status_id=ins_status_id,
                        codigo_integracao=ci_ins,
                        email_externo_id=email_ext[:80],
                        cliente_helpdesk_id=cliente_helpdesk_id_norm,
                        cliente_helpdesk_col=chd_col,
                    )
                    try:
                        cursor.execute(
                            f"""
                            INSERT INTO {qn(chamado_tbl)} (
                                {qn("titulo")},
                                {qn("descricao")},
                                {qn(status_col)},
                                {qn("solicitante_id")},
                                {qn("prioridade")},
                                {qn("sla_horas")},
                                {qn("codigo_helpdesk_api")},
                                {qn("email_externo_id")},
                                {qn("email_registro_json")},
                                {qn(chd_col)},
                                {qn("filial_id")},
                                {qn("subcliente_id")},
                                {qn("softdesk_id")},
                                {qn("codigo_integracao")},
                                {qn("integrado_softdesk")},
                                {qn("integracao_status")},
                                {qn("integracao_ultimo_erro")},
                                {qn("criado_em")},
                                {qn("atualizado_em")}
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            RETURNING {qn("id")}
                            """,
                            [
                                titulo_ins,
                                desc_ins,
                                ins_status_id,
                                int(sol_id),
                                prior,
                                sla_h,
                                cod_api,
                                email_ext,
                                email_reg_json,
                                cliente_helpdesk_id_norm,
                                novo_filial_id,
                                novo_subcliente_id,
                                sid_ins,
                                ci_ins,
                                True,
                                "enviado",
                                "",
                                now_ts,
                                now_ts,
                            ],
                        )
                        ins_one = cursor.fetchone()
                        if not ins_one:
                            return _base_result(ok=False, steps=steps, detail="INSERT não retornou id.")
                        cid_new = int(ins_one[0])
                    except IntegrityError as exc:
                        logger.warning(
                            "dossie_sync.insert_integrity",
                            extra={"codigo": codigo, "error": str(exc)},
                        )
                        return _base_result(
                            ok=False,
                            steps=steps,
                            detail=f"INSERT falhou (integridade): {exc}",
                        )

                    ins_hist_sql = f"""
                        INSERT INTO {qn(hist_tbl)} (
                            {qn("chamado_id")},
                            {qn("status_anterior")},
                            {qn("status_novo")},
                            {qn("campo")},
                            {qn("valor_antigo")},
                            {qn("valor_novo")},
                            {qn("usuario_id")},
                            {qn("observacao")},
                            {qn("criado_em")}
                        ) VALUES (%s, %s, %s, NULL, NULL, NULL, NULL, %s, %s)
                    """
                    cursor.execute(
                        ins_hist_sql,
                        [
                            cid_new,
                            None,
                            str(ins_status_id)[:20],
                            "Chamado criado a partir do dossiê Softdesk (micro-sap).",
                            now_ts,
                        ],
                    )
                    step("6d_historico_criacao", "INSERT inicial em helpdesk_chamadohistorico", chamado_id=cid_new)
                    ativ_ins = persist_atividades_from_dossie(
                        cursor=cursor,
                        qn=qn,
                        chamado_id=cid_new,
                        inner=inner,
                        dossie=dossie,
                        steps=steps,
                    )
                    step("6e_insert_ok", "Chamado criado no Conversys", chamado_id=cid_new)
                    return _base_result(
                        ok=True,
                        steps=steps,
                        chamado_id=cid_new,
                        created=True,
                        updated=False,
                        dossie_extraction=extraction,
                        field_comparisons=comparisons,
                        database={
                            "insert_executed": True,
                            "historico_inserts": 1,
                            "atividades": ativ_ins,
                        },
                        detail="Chamado criado no banco (não existia linha com este codigo_helpdesk_api).",
                    )

                cid, cur_titulo, cur_desc, cur_status, cur_sid, cur_integ, cur_int_stat, cur_chd, cur_filial, cur_sub = row
                cur_titulo = cur_titulo or ""
                cur_desc = cur_desc or ""
                cur_status = "" if cur_status is None else str(cur_status).strip()
                cur_integ = bool(cur_integ)
                cur_int_stat = (cur_int_stat or "").strip()

                antes = {
                    "chamado_id": cid,
                    "titulo": (cur_titulo or "")[:120],
                    "descricao_len": len(cur_desc or ""),
                    status_col: cur_status,
                    "softdesk_id": cur_sid,
                    chd_col: cur_chd,
                    "filial_id": cur_filial,
                    "subcliente_id": cur_sub,
                    "integrado_softdesk": cur_integ,
                    "integracao_status": cur_int_stat,
                }
                step("7_estado_banco", "Registro atual no banco", **antes)

                cur_status_norm = _coerce_int_id(cur_status)

                updates: list[str] = []
                params: list[Any] = []
                historico_rows: list[tuple[Any, ...]] = []
                changed_fields: list[str] = []

                obs = "Sincronização RetornaDossie (micro-sap)"

                def add_hist(
                    *,
                    st_old: str | None = None,
                    st_new: str | None = None,
                    campo: str | None = None,
                    v_old: str | None = None,
                    v_new: str | None = None,
                ) -> None:
                    historico_rows.append(
                        (cid, st_old, st_new, campo, v_old, v_new, obs[:255])
                    )

                def cmp_field(
                    name: str,
                    *,
                    novo: Any,
                    atual: Any,
                    aplicar: bool,
                    motivo_skip: str | None = None,
                ) -> None:
                    rec: dict[str, Any] = {
                        "campo": name,
                        "valor_banco": atual,
                        "valor_dossie": novo,
                        "acao": "atualizar" if aplicar else "ignorar",
                    }
                    if motivo_skip:
                        rec["motivo"] = motivo_skip
                    comparisons.append(rec)

                if novo_titulo is not None:
                    aplicar = novo_titulo != (cur_titulo or "").strip()
                    cmp_field(
                        "titulo",
                        novo=novo_titulo,
                        atual=cur_titulo,
                        aplicar=aplicar,
                        motivo_skip=None if aplicar else "igual ao banco",
                    )
                    if aplicar:
                        updates.append(f"{qn('titulo')} = %s")
                        params.append(novo_titulo)
                        changed_fields.append("titulo")
                        add_hist(campo="titulo", v_old=cur_titulo[:4000], v_new=novo_titulo[:4000])
                else:
                    comparisons.append(
                        {
                            "campo": "titulo",
                            "valor_banco": (cur_titulo or "")[:120],
                            "valor_dossie": None,
                            "acao": "ignorar",
                            "motivo": "não encontrado no JSON",
                        }
                    )

                if nova_desc is not None:
                    aplicar = nova_desc != (cur_desc or "").strip()
                    cmp_field(
                        "descricao",
                        novo=f"({len(nova_desc)} caracteres)",
                        atual=f"({len(cur_desc or '')} caracteres)",
                        aplicar=aplicar,
                        motivo_skip=None if aplicar else "igual ao banco",
                    )
                    if aplicar:
                        updates.append(f"{qn('descricao')} = %s")
                        params.append(nova_desc)
                        changed_fields.append("descricao")
                        add_hist(campo="descricao", v_old=(cur_desc or "")[:4000], v_new=nova_desc[:4000])
                else:
                    comparisons.append(
                        {
                            "campo": "descricao",
                            "acao": "ignorar",
                            "motivo": "não encontrado no JSON",
                        }
                    )

                if novo_status_id is not None:
                    aplicar = novo_status_id != cur_status_norm
                    cmp_field(
                        status_col,
                        novo=novo_status_id,
                        atual=cur_status,
                        aplicar=aplicar,
                        motivo_skip=None if aplicar else "igual ao banco",
                    )
                    if aplicar:
                        updates.append(f"{qn(status_col)} = %s")
                        params.append(novo_status_id)
                        changed_fields.append(status_col)
                        add_hist(
                            st_old=None if cur_status is None else str(cur_status),
                            st_new=str(novo_status_id),
                        )
                elif status_needles:
                    comparisons.append(
                        {
                            "campo": status_col,
                            "valor_dossie_needles": status_needles,
                            "acao": "ignorar",
                            "motivo": (
                                "nenhum registro com codigo_integracao igual a nenhum candidato do JSON "
                                f"({status_lookup_detail})"
                            ),
                        }
                    )
                else:
                    comparisons.append(
                        {
                            "campo": status_col,
                            "acao": "ignorar",
                            "motivo": "não encontrado no JSON",
                        }
                    )

                if novo_sid is not None:
                    aplicar = novo_sid != cur_sid
                    cmp_field(
                        "softdesk_id",
                        novo=novo_sid,
                        atual=cur_sid,
                        aplicar=aplicar,
                        motivo_skip=None if aplicar else "igual ao banco",
                    )
                    if aplicar:
                        updates.append(f"{qn('softdesk_id')} = %s")
                        params.append(novo_sid)
                        changed_fields.append("softdesk_id")
                        add_hist(
                            campo="softdesk_id",
                            v_old="" if cur_sid is None else str(cur_sid),
                            v_new=str(novo_sid),
                        )
                else:
                    comparisons.append(
                        {
                            "campo": "softdesk_id",
                            "acao": "ignorar",
                            "motivo": "não numérico ou ausente no JSON",
                        }
                    )

                if cliente_helpdesk_id_norm is not None:
                    cur_chd_norm = _coerce_int_id(cur_chd)
                    aplicar = cliente_helpdesk_id_norm != cur_chd_norm
                    cmp_field(
                        chd_col,
                        novo=cliente_helpdesk_id_norm,
                        atual=cur_chd,
                        aplicar=aplicar,
                        motivo_skip=None if aplicar else "igual ao banco",
                    )
                    if aplicar:
                        updates.append(f"{qn(chd_col)} = %s")
                        params.append(cliente_helpdesk_id_norm)
                        changed_fields.append(chd_col)
                        add_hist(
                            campo=chd_col,
                            v_old="" if cur_chd is None else str(cur_chd),
                            v_new=str(cliente_helpdesk_id_norm),
                        )
                else:
                    comparisons.append(
                        {
                            "campo": chd_col,
                            "acao": "ignorar",
                            "motivo": "cliente_helpdesk_id não informado na integração",
                        }
                    )

                for fk_name, novo_fk, cur_fk in (
                    ("filial_id", novo_filial_id, cur_filial),
                    ("subcliente_id", novo_subcliente_id, cur_sub),
                ):
                    if novo_fk is None:
                        comparisons.append(
                            {
                                "campo": fk_name,
                                "valor_banco": cur_fk,
                                "acao": "ignorar",
                                "motivo": fs_res.detail.get(
                                    "filial_lookup" if fk_name == "filial_id" else "subcliente_lookup",
                                    "não resolvido no catálogo",
                                ),
                            }
                        )
                        continue
                    cur_fk_norm = _coerce_int_id(cur_fk)
                    aplicar = int(novo_fk) != cur_fk_norm
                    cmp_field(
                        fk_name,
                        novo=novo_fk,
                        atual=cur_fk,
                        aplicar=aplicar,
                        motivo_skip=None if aplicar else "igual ao banco",
                    )
                    if aplicar:
                        updates.append(f"{qn(fk_name)} = %s")
                        params.append(int(novo_fk))
                        changed_fields.append(fk_name)
                        add_hist(
                            campo=fk_name,
                            v_old="" if cur_fk is None else str(cur_fk),
                            v_new=str(novo_fk),
                        )

                integ_aplicar = not cur_integ or cur_int_stat != "enviado"
                comparisons.append(
                    {
                        "campo": "integracao",
                        "integrado_softdesk_banco": cur_integ,
                        "integracao_status_banco": cur_int_stat,
                        "acao": "atualizar" if integ_aplicar else "ignorar",
                        "motivo": None if integ_aplicar else "já enviado",
                    }
                )
                if integ_aplicar:
                    updates.append(f"{qn('integrado_softdesk')} = %s")
                    params.append(True)
                    updates.append(f"{qn('integracao_status')} = %s")
                    params.append("enviado")
                    changed_fields.extend(["integrado_softdesk", "integracao_status"])
                    add_hist(
                        campo="integracao_status",
                        v_old=cur_int_stat or "—",
                        v_new="enviado",
                    )

                if not updates:
                    step("8_chamado", "Nenhum UPDATE necessário no chamado", historico_inserts=0)
                    atividades_stats = persist_atividades_from_dossie(
                        cursor=cursor,
                        qn=qn,
                        chamado_id=int(cid),
                        inner=inner,
                        dossie=dossie,
                        steps=steps,
                    )
                    return _base_result(
                        ok=True,
                        steps=steps,
                        chamado_id=cid,
                        updated=False,
                        dossie_extraction=extraction,
                        field_comparisons=comparisons,
                        database={
                            "antes": antes,
                            "update_executed": False,
                            "historico_inserts": 0,
                            "atividades": atividades_stats,
                        },
                        detail="Nenhum campo a atualizar em relação ao banco.",
                    )

                updates.append(f"{qn('atualizado_em')} = %s")
                params.append(timezone.now())

                params.append(cid)
                set_clause = ", ".join(updates)
                step(
                    "8_sql_update",
                    "UPDATE helpdesk_chamado",
                    campos=changed_fields + ["atualizado_em"],
                    set_clauses_count=len(updates),
                )
                cursor.execute(
                    f"UPDATE {qn(chamado_tbl)} SET {set_clause} WHERE {qn('id')} = %s",
                    params,
                )

                ins = f"""
                    INSERT INTO {qn(hist_tbl)} (
                        {qn("chamado_id")},
                        {qn("status_anterior")},
                        {qn("status_novo")},
                        {qn("campo")},
                        {qn("valor_antigo")},
                        {qn("valor_novo")},
                        {qn("usuario_id")},
                        {qn("observacao")},
                        {qn("criado_em")}
                    ) VALUES (%s, %s, %s, %s, %s, %s, NULL, %s, %s)
                """
                now = timezone.now()
                for h in historico_rows:
                    cursor.execute(ins, [*h, now])

                step(
                    "9_historico",
                    "INSERT em helpdesk_chamadohistorico",
                    linhas=len(historico_rows),
                )
                atividades_stats = persist_atividades_from_dossie(
                    cursor=cursor,
                    qn=qn,
                    chamado_id=int(cid),
                    inner=inner,
                    dossie=dossie,
                    steps=steps,
                )
                step(
                    "10_commit",
                    "Transação gravada no PostgreSQL (Conversys)",
                    chamado_id=cid,
                    atividades_resumo={
                        "inseridas": atividades_stats.get("inserted"),
                        "atualizadas": atividades_stats.get("updated"),
                    },
                )

        return _base_result(
            ok=True,
            steps=steps,
            chamado_id=cid,
            updated=True,
            fields=changed_fields,
            changes_count=len(historico_rows),
            dossie_extraction=extraction,
            field_comparisons=comparisons,
            database={
                "antes": antes,
                "update_executed": True,
                "historico_inserts": len(historico_rows),
                "campos_alterados": changed_fields,
                "atividades": atividades_stats,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("dossie_sync.failed", extra={"codigo": codigo})
        steps.append({"phase": "erro", "message": str(exc)[:500], "data": {"tipo": type(exc).__name__}})
        return _base_result(ok=False, steps=steps, detail=str(exc)[:2000])
