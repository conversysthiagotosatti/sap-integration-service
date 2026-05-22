"""
Sincroniza usuários da API Softdesk para ``userprofiles`` no PostgreSQL do Conversys.

Objetivo: gravar o ID do usuário Softdesk no campo ``codigo_usuario_softdesk``
do perfil, localizando o registro por uma chave de correspondência (padrão:
``codigo_usuario_sap``).
"""
from __future__ import annotations

import logging
from collections import deque
from typing import Any

import psycopg
from django.conf import settings
from django.db import connections, transaction

from integrations.users_conversys_sync import (
    _TABLE_RE,
    _profile_table_candidates,
    _qualified_table,
    _table_columns,
    _user_table_candidates,
)
from softdesk_sync.exceptions import SoftdeskAPIError
from softdesk_sync.client import SoftdeskAPIClient
from softdesk_sync.pagination import extract_items_and_next_page
from softdesk_sync.tenant_config import softdesk_cliente_codigo

logger = logging.getLogger(__name__)


def _conversys_postgres_connect() -> psycopg.Connection:
    """Cliente PostgreSQL nativo (psycopg 3). Mesmos parâmetros do alias Django ``conversys``."""
    cfg = settings.DATABASES["conversys"]
    return psycopg.connect(
        host=str(cfg.get("HOST") or "127.0.0.1"),
        port=int(cfg.get("PORT") or 5432),
        dbname=str(cfg.get("NAME") or ""),
        user=str(cfg.get("USER") or ""),
        password=str(cfg.get("PASSWORD") or ""),
    )


def fetch_user_profiles_table_preview() -> dict[str, Any]:
    """
    Lê a tabela ``user_profiles`` no PostgreSQL Conversys (SELECT direto) para o painel de validação.
    Retorna colunas + linhas como listas de strings (sem ORM).
    """
    limit = max(
        1,
        min(
            int(getattr(settings, "SOFTDESK_VALIDATION_USER_PROFILES_LIMIT", 500)),
            5000,
        ),
    )
    out: dict[str, Any] = {
        "user_profiles_qualified_name": "",
        "user_profiles_columns": [],
        "user_profiles_rows": [],
        "user_profiles_error": "",
        "user_profiles_limit": limit,
    }
    if "conversys" not in settings.DATABASES:
        out["user_profiles_error"] = (
            "Banco conversys não configurado. Defina CONVERSYS_POSTGRES_* no .env."
        )
        return out

    profile_table = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_TABLE", "user_profiles") or ""
    ).strip()
    if not profile_table or not _TABLE_RE.match(profile_table):
        out["user_profiles_error"] = "CONVERSYS_SOFTDESK_USERPROFILE_TABLE inválido."
        return out

    profile_schema_hint = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_TABLE_SCHEMA", "").strip()
        or getattr(settings, "CONVERSYS_USERPROFILE_TABLE_SCHEMA", "").strip()
        or None
    )
    qn = connections["conversys"].ops.quote_name

    try:
        with _conversys_postgres_connect() as pg_conn:
            with pg_conn.cursor() as cursor:
                profile_cols, ps_s, ps_r = _table_columns(
                    cursor,
                    profile_table,
                    using="conversys",
                    schema_hint=profile_schema_hint,
                    candidates=_profile_table_candidates(profile_table),
                )
                if not profile_cols or not ps_r:
                    out["user_profiles_error"] = (
                        f"Tabela «{profile_table}» não encontrada no PostgreSQL (conversys)."
                    )
                    return out

                profile_ref = _qualified_table(qn, ps_s, ps_r)
                order_col = next(
                    (c for c in ("id", "user_id") if c in profile_cols),
                    sorted(profile_cols)[0],
                )

                cursor.execute(
                    f"""
                    SELECT * FROM {profile_ref}
                    ORDER BY {qn(order_col)} ASC NULLS LAST
                    LIMIT %s
                    """,
                    [limit],
                )
                desc = cursor.description or ()
                colnames: list[str] = []
                for d in desc:
                    try:
                        colnames.append(str(d.name))
                    except AttributeError:
                        colnames.append(str(d[0]))
                raw_rows = cursor.fetchall()
                rows_display: list[list[str]] = []
                for r in raw_rows:
                    rows_display.append(["" if v is None else str(v) for v in r])

                out["user_profiles_qualified_name"] = f"{ps_s}.{ps_r}"
                out["user_profiles_columns"] = colnames
                out["user_profiles_rows"] = rows_display
    except Exception as exc:  # noqa: BLE001
        logger.exception("fetch_user_profiles_table_preview_failed")
        out["user_profiles_error"] = str(exc)[:2000]

    return out


def _csv_candidates(raw: str, *, fallback: str) -> list[str]:
    vals = [x.strip() for x in (raw or fallback).split(",")]
    return [x for x in vals if x]


def _unwrap_user_record(item: dict[str, Any]) -> dict[str, Any]:
    for key in ("usuario", "Usuario", "user", "User"):
        inner = item.get(key)
        if isinstance(inner, dict):
            return inner
    return item


def _record_has_softdesk_usuario_shape(d: dict[str, Any]) -> bool:
    """
    Distingue linha de usuário da API de objetos parecidos (ex.: cliente com codigo+nome).
    """
    u = _unwrap_user_record(d)
    if u.get("login") or u.get("email") or u.get("eMail"):
        return True
    if u.get("nome") and ("status" in u or "data_expiracao" in u):
        return True
    return False


def _deep_find_usuario_record_list(root: Any) -> list[dict[str, Any]]:
    """
    Localiza lista de usuários quando o JSON não usa só ``results``/``items``/``data`` como lista.
    Também cobre ``data`` como objeto único ou estruturas aninhadas.
    """
    dq: deque[Any] = deque([root])
    seen: set[int] = set()
    while dq:
        obj = dq.popleft()
        oid = id(obj)
        if oid in seen:
            continue
        seen.add(oid)

        if isinstance(obj, list):
            dicts = [x for x in obj if isinstance(x, dict)]
            if dicts and any(_record_has_softdesk_usuario_shape(d) for d in dicts[: min(25, len(dicts))]):
                return [_unwrap_user_record(x) for x in dicts]
            for x in obj:
                if isinstance(x, (dict, list)):
                    dq.append(x)
        elif isinstance(obj, dict):
            if _record_has_softdesk_usuario_shape(obj):
                return [_unwrap_user_record(obj)]
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    dq.append(v)

    if isinstance(root, dict) and _record_has_softdesk_usuario_shape(root):
        return [_unwrap_user_record(root)]
    return []


def _first_present(item: dict[str, Any], fields: list[str]) -> Any:
    for field in fields:
        if field not in item:
            continue
        val = item.get(field)
        if val is None:
            continue
        if isinstance(val, str) and not val.strip():
            continue
        return val
    return None


def _softdesk_record_email_value(item: dict[str, Any], email_fields: list[str]) -> Any:
    """Prioriza a chave ``email`` do registro; senão usa os aliases em ``email_fields``."""
    raw = item.get("email")
    if raw is not None:
        if isinstance(raw, str) and not raw.strip():
            pass
        else:
            return raw
    return _first_present(item, email_fields)


def _normalize_match(v: Any) -> str | int | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    s = str(v).strip()
    if not s:
        return None
    if s.isdigit():
        try:
            return int(s)
        except ValueError:
            return s
    return s


def _normalize_softdesk_id(v: Any) -> str | int | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    s = str(v).strip()
    if not s:
        return None
    if s.isdigit():
        try:
            return int(s)
        except ValueError:
            return s
    return s[:128]


def _filter_param_candidates(configured: str) -> list[str]:
    out: list[str] = []
    for name in (
        (configured or "").strip(),
        "company_id",
        "company",
        "tenant",
        "empresa",
        "id_empresa",
        "idempresa",
    ):
        if name and name not in out:
            out.append(name)
    return out


def _is_filter_required_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "nenhum filtro foi aplicado" in msg or ("http 404" in msg and "filtro" in msg)


def _extract_items(data: Any) -> tuple[list[dict[str, Any]], int | None]:
    items, next_page = extract_items_and_next_page(data)
    if not items and isinstance(data, dict):
        inner = data.get("data")
        if isinstance(inner, dict):
            inner_list = _deep_find_usuario_record_list(inner)
            if inner_list:
                return inner_list, next_page
        items = [data]
    return [x for x in items if isinstance(x, dict)], next_page


def iter_softdesk_usuario_records_from_payload(data: Any) -> list[dict[str, Any]]:
    """Normaliza o payload bruto da API de usuários numa lista de dicts (mesma lógica que o fetch paginado)."""
    if isinstance(data, list):
        return [_unwrap_user_record(x) for x in data if isinstance(x, dict)]

    items, _ = extract_items_and_next_page(data)
    if items:
        return [_unwrap_user_record(x) for x in items]

    if isinstance(data, dict):
        deep = _deep_find_usuario_record_list(data)
        if deep:
            return deep
        if _record_has_softdesk_usuario_shape(data):
            return [_unwrap_user_record(data)]

    items_fb, _ = _extract_items(data)
    return [_unwrap_user_record(x) for x in items_fb]


def _ordered_unique_email_pairs_from_softdesk_payload(data: Any) -> list[tuple[str, str]]:
    """
    E-mails únicos na ordem de aparição: tuplas (normalizado_lower, texto_exibido).
    """
    records = iter_softdesk_usuario_records_from_payload(data)
    email_fields = _csv_candidates(
        getattr(settings, "SOFTDESK_USUARIO_EMAIL_FIELDS", ""),
        fallback="email,eMail,Email,email_address",
    )

    def norm_email(v: Any) -> str:
        if v is None:
            return ""
        return str(v).strip().lower()[:320]

    ordered_unique: list[tuple[str, str]] = []
    seen_norm: set[str] = set()
    for item in records:
        raw = _softdesk_record_email_value(item, email_fields)
        n = norm_email(raw)
        if not n:
            continue
        disp = str(raw).strip()[:320] if raw is not None else n
        if n not in seen_norm:
            seen_norm.add(n)
            ordered_unique.append((n, disp))
    return ordered_unique


def extract_softdesk_payload_emails_ordered_unique(data: Any) -> list[str]:
    """Lista de e-mails únicos (ordem de aparição no JSON), campo ``email`` prioritário."""
    return [disp for _n, disp in _ordered_unique_email_pairs_from_softdesk_payload(data)]


def _coerce_softdesk_usuario_status(v: Any) -> int | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        s = v.strip()
        if s.isdigit() or (s.startswith("-") and len(s) > 1 and s[1:].isdigit()):
            try:
                return int(s)
            except ValueError:
                return None
    return None


def _softdesk_record_codigo_int(item: dict[str, Any]) -> int | None:
    """Resolve o ID numérico Softdesk a partir de ``SOFTDESK_USUARIO_ID_FIELDS``."""
    id_fields = _csv_candidates(
        getattr(settings, "SOFTDESK_USUARIO_ID_FIELDS", ""),
        fallback="codigo,id,id_usuario,codigo_usuario,codigo_usuario_softdesk",
    )
    raw = _first_present(item, id_fields)
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def persist_softdesk_usuario_api_payload(softdesk_cliente_codigo: str, data: Any) -> dict[str, int]:
    """
    Grava ou atualiza linhas em ``SoftdeskUsuarioImport`` a partir do JSON da API de usuários.
    """
    from integrations.models import SoftdeskUsuarioImport

    cliente_key = (softdesk_cliente_codigo or "").strip()[:32]
    if not cliente_key:
        return {"saved": 0, "skipped": 0, "errors": 0}

    email_fields = _csv_candidates(
        getattr(settings, "SOFTDESK_USUARIO_EMAIL_FIELDS", ""),
        fallback="email,eMail,Email,email_address",
    )

    records = iter_softdesk_usuario_records_from_payload(data)
    saved = 0
    skipped = 0
    errors = 0
    for item in records:
        codigo_int = _softdesk_record_codigo_int(item)
        if codigo_int is None:
            skipped += 1
            continue
        try:
            ev = _softdesk_record_email_value(item, email_fields)
            email_str = "" if ev is None else str(ev).strip()[:320]
            SoftdeskUsuarioImport.objects.update_or_create(
                softdesk_cliente_codigo=cliente_key,
                codigo=codigo_int,
                defaults={
                    "nome": str(item.get("nome") or "")[:512],
                    "login": str(item.get("login") or "")[:256],
                    "data_expiracao": str(item.get("data_expiracao") or "")[:128],
                    "status": _coerce_softdesk_usuario_status(item.get("status")),
                    "email": email_str,
                    "payload_json": item,
                },
            )
            saved += 1
        except Exception:  # noqa: BLE001
            logger.exception(
                "persist_softdesk_usuario_api_payload_failed codigo=%s cliente=%s",
                codigo_int,
                cliente_key,
            )
            errors += 1

    return {"saved": saved, "skipped": skipped, "errors": errors}


def fetch_softdesk_usuario_import_preview(softdesk_cliente_codigo: str) -> dict[str, Any]:
    """
    Lê ``SoftdeskUsuarioImport`` no banco default do Django para exibir no painel após gravar o JSON.
    """
    from integrations.models import SoftdeskUsuarioImport

    out: dict[str, Any] = {
        "softdesk_import_columns": [],
        "softdesk_import_rows": [],
        "softdesk_import_total": 0,
        "softdesk_import_limit": 0,
        "softdesk_import_error": "",
    }
    ck = (softdesk_cliente_codigo or "").strip()[:32]
    if not ck:
        return out

    limit = max(
        1,
        min(
            int(getattr(settings, "SOFTDESK_VALIDATION_IMPORT_PREVIEW_LIMIT", 2000)),
            5000,
        ),
    )
    out["softdesk_import_limit"] = limit

    try:
        qs = SoftdeskUsuarioImport.objects.filter(softdesk_cliente_codigo=ck).order_by("codigo")
        out["softdesk_import_total"] = qs.count()
        colnames = [
            "codigo",
            "nome",
            "login",
            "email",
            "status",
            "data_expiracao",
            "updated_at",
        ]
        rows_display: list[list[str]] = []
        for o in qs[:limit]:
            rows_display.append(
                [
                    str(o.codigo),
                    o.nome or "",
                    o.login or "",
                    o.email or "",
                    "" if o.status is None else str(o.status),
                    o.data_expiracao or "",
                    o.updated_at.isoformat() if o.updated_at else "",
                ]
            )
        out["softdesk_import_columns"] = colnames
        out["softdesk_import_rows"] = rows_display
    except Exception as exc:  # noqa: BLE001
        logger.exception("fetch_softdesk_usuario_import_preview_failed")
        out["softdesk_import_error"] = str(exc)[:2000]

    return out


def _conversys_users_rows_for_email_pairs(
    pairs: list[tuple[str, str]],
    *,
    log_event: str = "conversys_users_email_lookup_failed",
) -> tuple[list[dict[str, Any]], str, str]:
    """
    Consulta a tabela ``users`` (alias Django ``conversys`` / banco historico_clientes) pelos e-mails.

    ``pairs``: tuplas ``(email_normalizado_lower, texto_exibição)``.
    Retorno: ``(linhas {email, user_id, found}, nome_qualificado_tabela, erro)``.
    """
    rows_out: list[dict[str, Any]] = []
    qualified = ""
    if not pairs:
        return rows_out, qualified, ""

    if "conversys" not in settings.DATABASES:
        return (
            [],
            "",
            "Banco conversys (historico_clientes) não configurado. Defina CONVERSYS_POSTGRES_* no .env.",
        )

    user_table = getattr(settings, "CONVERSYS_SOFTDESK_API_USERS_TABLE", "users").strip()
    pk_col = getattr(settings, "CONVERSYS_SOFTDESK_API_USERS_PK_COLUMN", "id").strip()
    schema_hint = (
        getattr(settings, "CONVERSYS_SOFTDESK_API_USERS_TABLE_SCHEMA", "").strip()
        or getattr(settings, "CONVERSYS_USER_TABLE_SCHEMA", "").strip()
        or None
    )

    match_raw = getattr(settings, "CONVERSYS_SOFTDESK_API_USERS_MATCH_COLUMNS", "").strip()
    if match_raw:
        match_cols_cfg = _csv_candidates(match_raw, fallback="email")
    else:
        ec = getattr(settings, "CONVERSYS_SOFTDESK_API_USERS_EMAIL_COLUMN", "email").strip()
        match_cols_cfg = [ec] if ec else []

    if not user_table or not _TABLE_RE.match(user_table):
        return [], "", "CONVERSYS_SOFTDESK_API_USERS_TABLE inválido."
    if not pk_col or not _TABLE_RE.match(pk_col):
        return [], "", "CONVERSYS_SOFTDESK_API_USERS_PK_COLUMN inválido."
    match_cols_cfg = [c for c in match_cols_cfg if c and _TABLE_RE.match(c)]
    if not match_cols_cfg:
        return [], "", "CONVERSYS_SOFTDESK_API_USERS_MATCH_COLUMNS inválido."

    norms = [t[0] for t in pairs]
    qn = connections["conversys"].ops.quote_name

    try:
        with _conversys_postgres_connect() as pg_conn:
            with pg_conn.cursor() as cursor:
                user_cols, us_s, us_r = _table_columns(
                    cursor,
                    user_table,
                    using="conversys",
                    schema_hint=schema_hint,
                    candidates=_user_table_candidates(user_table),
                )
                if not user_cols or not us_r:
                    return (
                        [],
                        "",
                        f"Tabela «{user_table}» não encontrada no PostgreSQL (conversys / historico_clientes).",
                    )
                if pk_col not in user_cols:
                    return (
                        [],
                        "",
                        f"Coluna PK {pk_col!r} ausente em {us_s}.{us_r}.",
                    )

                match_cols = []
                seen_mc: set[str] = set()
                for c in match_cols_cfg:
                    if c in user_cols and c not in seen_mc:
                        seen_mc.add(c)
                        match_cols.append(c)
                if not match_cols:
                    return (
                        [],
                        "",
                        f"Nenhuma coluna de {match_cols_cfg!r} existe em {us_s}.{us_r} "
                        f"(colunas: {sorted(user_cols)[:40]}…). Ajuste CONVERSYS_SOFTDESK_API_USERS_MATCH_COLUMNS.",
                    )

                user_ref = _qualified_table(qn, us_s, us_r)
                or_clauses = [
                    f"lower(trim({qn(c)}::text)) = ANY(%s)" for c in match_cols
                ]
                sel_exprs = [qn(pk_col)] + [
                    f"lower(trim({qn(c)}::text))" for c in match_cols
                ]
                cursor.execute(
                    f"""
                    SELECT {", ".join(sel_exprs)}
                    FROM {user_ref}
                    WHERE {" OR ".join(or_clauses)}
                    """,
                    [norms] * len(match_cols),
                )
                db_map: dict[str, Any] = {}
                for row in cursor.fetchall():
                    uid = row[0]
                    for cell in row[1:]:
                        if cell is None:
                            continue
                        key = str(cell).strip().lower()
                        if key and key not in db_map:
                            db_map[key] = uid

                qualified = f"{us_s}.{us_r}"
                for n, disp in pairs:
                    uid = db_map.get(n)
                    rows_out.append(
                        {
                            "email": disp,
                            "user_id": "" if uid is None else str(uid),
                            "found": uid is not None,
                        }
                    )
    except Exception as exc:  # noqa: BLE001
        logger.exception(log_event)
        return [], "", str(exc)[:2000]

    return rows_out, qualified, ""


def match_softdesk_import_emails_to_conversys_users(softdesk_cliente_codigo: str) -> dict[str, Any]:
    """
    Lê e-mails da tabela Django ``softdesk_usuario_imports`` e resolve ids na tabela ``users``
    do PostgreSQL ``conversys`` (historico_clientes).
    """
    from integrations.models import SoftdeskUsuarioImport

    out: dict[str, Any] = {
        "import_email_user_rows": [],
        "import_email_user_lookup_error": "",
        "import_email_users_table_qualified": "",
    }
    ck = (softdesk_cliente_codigo or "").strip()[:32]
    if not ck:
        return out

    qs = (
        SoftdeskUsuarioImport.objects.filter(softdesk_cliente_codigo=ck)
        .exclude(email="")
        .order_by("codigo")
    )
    seen: set[str] = set()
    pairs: list[tuple[str, str]] = []
    for row in qs.iterator(chunk_size=500):
        em = (row.email or "").strip()
        if not em:
            continue
        n = em.lower()[:320]
        if n in seen:
            continue
        seen.add(n)
        pairs.append((n, em[:320]))

    if not pairs:
        return out

    rows, qualified, err = _conversys_users_rows_for_email_pairs(
        pairs,
        log_event="match_softdesk_import_emails_to_conversys_users_failed",
    )
    out["import_email_user_rows"] = rows
    out["import_email_users_table_qualified"] = qualified
    out["import_email_user_lookup_error"] = err
    return out


def match_softdesk_payload_emails_to_conversys_users(data: Any) -> dict[str, Any]:
    """
    Extrai e-mails únicos (ordem de aparição) do JSON da API Softdesk e consulta a tabela ``users``
    no PostgreSQL conversys. Retorna linhas ``email``, ``user_id``, ``found``.
    """
    out: dict[str, Any] = {
        "email_user_rows": [],
        "email_user_lookup_error": "",
        "users_table_qualified": "",
        "extracted_emails": [],
    }
    pairs = _ordered_unique_email_pairs_from_softdesk_payload(data)
    out["extracted_emails"] = [disp for _n, disp in pairs]

    if not pairs:
        return out

    rows, qualified, err = _conversys_users_rows_for_email_pairs(
        pairs,
        log_event="match_softdesk_payload_emails_to_conversys_users_failed",
    )
    out["email_user_rows"] = rows
    out["users_table_qualified"] = qualified
    out["email_user_lookup_error"] = err
    return out


def sync_softdesk_import_to_userprofile_via_email_assoc(
    *,
    softdesk_client_code: str,
) -> dict[str, Any]:
    """
    Usa a importação Django ``softdesk_usuario_imports`` e o cruzamento e-mail → ``auth_user``/``users``
    no PostgreSQL conversys (historico_clientes) para atualizar ``user_profiles``:

    - Coluna ``CONVERSYS_SOFTDESK_USERPROFILE_SOFTDESK_ID_COLUMN`` (ex.: ``id_softdesk``)
      recebe o ``codigo`` Softdesk da importação.
    - Coluna ``CONVERSYS_SOFTDESK_IMPORT_PROFILE_USER_KEY_COLUMN`` ou, se vazia,
      ``CONVERSYS_SOFTDESK_USERPROFILE_USER_ID_COLUMN`` (ex.: ``user_id``)
      deve coincidir com o ``id`` do usuário na tabela de login.

    Apenas linhas com e-mail resolvido para um usuário no banco são consideradas.
    Comportamento de gravação: ``UPDATE`` em perfis já existentes (igual à integração por JSON).
    """
    from integrations.models import SoftdeskUsuarioImport

    softdesk_client = (softdesk_client_code or "").strip()
    if not softdesk_client:
        raise ValueError("softdesk_client_code é obrigatório.")
    if "conversys" not in settings.DATABASES:
        raise RuntimeError("Configure CONVERSYS_POSTGRES_DB (historico_clientes).")

    profile_table = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_TABLE", "user_profiles") or ""
    ).strip()
    if not profile_table or not _TABLE_RE.match(profile_table):
        raise ValueError("CONVERSYS_SOFTDESK_USERPROFILE_TABLE inválido.")

    softdesk_id_col = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_SOFTDESK_ID_COLUMN", "id_softdesk") or ""
    ).strip()
    default_uid_col = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_USER_ID_COLUMN", "user_id") or ""
    ).strip()
    link_col = (
        getattr(settings, "CONVERSYS_SOFTDESK_IMPORT_PROFILE_USER_KEY_COLUMN", "").strip()
        or default_uid_col
    ).strip()

    if not softdesk_id_col or not _TABLE_RE.match(softdesk_id_col):
        raise ValueError("CONVERSYS_SOFTDESK_USERPROFILE_SOFTDESK_ID_COLUMN inválido.")
    if not link_col or not _TABLE_RE.match(link_col):
        raise ValueError(
            "CONVERSYS_SOFTDESK_IMPORT_PROFILE_USER_KEY_COLUMN / USER_ID_COLUMN inválido."
        )

    ck = softdesk_client[:32]

    qs = SoftdeskUsuarioImport.objects.filter(softdesk_cliente_codigo=ck).order_by("codigo")
    pairs_unique: list[tuple[str, str]] = []
    rows_codigo_norm: list[tuple[int, str]] = []
    seen_norm: set[str] = set()
    skipped_no_codigo = 0

    for imp in qs.iterator(chunk_size=500):
        em = (imp.email or "").strip()
        if not em:
            continue
        try:
            codigo_sd = int(imp.codigo)
        except (TypeError, ValueError):
            skipped_no_codigo += 1
            continue
        n = em.lower()[:320]
        rows_codigo_norm.append((codigo_sd, n))
        if n not in seen_norm:
            seen_norm.add(n)
            pairs_unique.append((n, em[:320]))

    if not pairs_unique:
        return {
            "ok": True,
            "softdesk_client_code": softdesk_client,
            "profile_table": "",
            "link_column": link_col,
            "softdesk_id_column": softdesk_id_col,
            "total_import_rows_with_email": 0,
            "updated": 0,
            "unchanged": 0,
            "not_found": 0,
            "skipped_no_auth_user": 0,
            "skipped_no_codigo": skipped_no_codigo,
            "errors_sample": [],
            "message": "Nenhuma linha na importação com e-mail e codigo para este cliente.",
        }

    lookup_rows, _uq, lookup_err = _conversys_users_rows_for_email_pairs(
        pairs_unique,
        log_event="sync_softdesk_import_to_userprofile_via_email_assoc_lookup_failed",
    )
    if lookup_err:
        return {
            "ok": False,
            "softdesk_client_code": softdesk_client,
            "error": lookup_err,
            "total_import_rows_with_email": len(rows_codigo_norm),
            "updated": 0,
            "unchanged": 0,
            "not_found": 0,
            "skipped_no_auth_user": 0,
            "skipped_no_codigo": skipped_no_codigo,
            "errors_sample": [],
        }

    norm_to_auth_id: dict[str, int] = {}
    for i, (n, _disp) in enumerate(pairs_unique):
        if i >= len(lookup_rows):
            break
        if lookup_rows[i].get("found"):
            try:
                norm_to_auth_id[n] = int(lookup_rows[i]["user_id"])
            except (TypeError, ValueError):
                continue

    qn = connections["conversys"].ops.quote_name
    profile_schema_hint = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_TABLE_SCHEMA", "").strip()
        or getattr(settings, "CONVERSYS_USERPROFILE_TABLE_SCHEMA", "").strip()
        or None
    )

    updated = 0
    unchanged = 0
    not_found = 0
    skipped_no_auth_user = 0
    errors: list[str] = []
    ps_s = ""
    ps_r = ""

    with _conversys_postgres_connect() as pg_conn:
        with pg_conn.cursor() as cursor:
            profile_cols, ps_s, ps_r = _table_columns(
                cursor,
                profile_table,
                using="conversys",
                schema_hint=profile_schema_hint,
                candidates=_profile_table_candidates(profile_table),
            )
            if not profile_cols or not ps_r:
                raise RuntimeError(
                    f"Tabela de perfil «{profile_table}» não encontrada no PostgreSQL (conversys)."
                )
            if softdesk_id_col not in profile_cols:
                raise RuntimeError(f"Coluna {softdesk_id_col!r} não existe em {ps_s}.{ps_r}.")
            if link_col not in profile_cols:
                raise RuntimeError(f"Coluna {link_col!r} não existe em {ps_s}.{ps_r}.")

            profile_ref = _qualified_table(qn, ps_s, ps_r)

            for idx, (codigo_sd, n) in enumerate(rows_codigo_norm):
                auth_uid = norm_to_auth_id.get(n)
                if auth_uid is None:
                    skipped_no_auth_user += 1
                    continue

                sp = f"sdimp_{idx}"
                try:
                    cursor.execute(f"SAVEPOINT {sp}")
                    cursor.execute(
                        f"""
                        UPDATE {profile_ref}
                        SET {qn(softdesk_id_col)} = %s
                        WHERE {qn(link_col)} = %s
                          AND {qn(softdesk_id_col)} IS DISTINCT FROM %s
                        """,
                        [codigo_sd, auth_uid, codigo_sd],
                    )
                    if cursor.rowcount > 0:
                        updated += cursor.rowcount
                        cursor.execute(f"RELEASE SAVEPOINT {sp}")
                        continue

                    cursor.execute(
                        f"""
                        SELECT {qn(softdesk_id_col)}
                        FROM {profile_ref}
                        WHERE {qn(link_col)} = %s
                        LIMIT 1
                        """,
                        [auth_uid],
                    )
                    row = cursor.fetchone()
                    if row is None:
                        not_found += 1
                    else:
                        unchanged += 1
                    cursor.execute(f"RELEASE SAVEPOINT {sp}")
                except Exception as exc:  # noqa: BLE001
                    cursor.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                    logger.exception(
                        "sync_softdesk_import_to_userprofile_via_email_assoc_row_failed idx=%s",
                        idx,
                    )
                    errors.append(
                        f"codigo={codigo_sd!r}, auth_user_id={auth_uid!r}: {exc}"[:400]
                    )

    logger.info(
        "sync_softdesk_import_to_userprofile_via_email_assoc_end client=%s "
        "total_rows=%s updated=%s unchanged=%s not_found=%s skipped_no_auth=%s "
        "skipped_no_codigo=%s errors=%s table=%s.%s link=%s softdesk_col=%s",
        softdesk_client,
        len(rows_codigo_norm),
        updated,
        unchanged,
        not_found,
        skipped_no_auth_user,
        skipped_no_codigo,
        len(errors),
        ps_s,
        ps_r,
        link_col,
        softdesk_id_col,
    )

    return {
        "ok": True,
        "softdesk_client_code": softdesk_client,
        "profile_table": f"{ps_s}.{ps_r}" if ps_r else "",
        "link_column": link_col,
        "softdesk_id_column": softdesk_id_col,
        "total_import_rows_with_email": len(rows_codigo_norm),
        "updated": updated,
        "unchanged": unchanged,
        "not_found": not_found,
        "skipped_no_auth_user": skipped_no_auth_user,
        "skipped_no_codigo": skipped_no_codigo,
        "errors_sample": errors[:15],
    }


def fetch_softdesk_user_rows(company_id: str | None = None) -> list[dict[str, Any]]:
    """
    Faz GET no endpoint de usuários do Softdesk e devolve registros normalizados.

    Aceita payload em lista direta, envelope com ``results/items/data`` ou objeto único.
    """
    client = SoftdeskAPIClient()
    path = getattr(settings, "SOFTDESK_USUARIOS_PATH", "api/api.php/usuario").strip().lstrip("/")
    page_size = int(getattr(settings, "SOFTDESK_USUARIOS_PAGE_SIZE", getattr(settings, "SOFTDESK_PAGE_SIZE", 50)))
    max_pages = int(
        getattr(
            settings,
            "SOFTDESK_USUARIOS_MAX_PAGES_PER_RUN",
            getattr(settings, "SOFTDESK_MAX_PAGES_PER_RUN", 50),
        )
    )
    first_page = int(getattr(settings, "SOFTDESK_FIRST_PAGE", 1))
    auto_next = bool(getattr(settings, "SOFTDESK_AUTO_INCREMENT_PAGE", True))
    page_param = getattr(settings, "SOFTDESK_PAGE_QUERY_PARAM", "page")
    size_param = getattr(settings, "SOFTDESK_PAGE_SIZE_QUERY_PARAM", "page_size")
    company_id = softdesk_cliente_codigo(
        company_id or getattr(settings, "SOFTDESK_DEFAULT_CLIENTE_ID", "")
    )
    company_param = (getattr(settings, "SOFTDESK_USUARIOS_COMPANY_PARAM", "") or "cliente").strip()
    company_param_candidates = _filter_param_candidates(company_param)

    rows: list[dict[str, Any]] = []
    page = first_page

    for _ in range(max(1, max_pages)):
        params: dict[str, Any] = {}
        params[page_param] = page
        if page_size > 0:
            params[size_param] = page_size
        if company_id and company_param:
            params[company_param] = company_id

        try:
            data = client.request_json("GET", path, params=params)
            items, next_page = _extract_items(data)
        except SoftdeskAPIError as exc:
            if not _is_filter_required_error(exc):
                raise
            if not company_id:
                raise RuntimeError(
                    "A API de usuários Softdesk exige filtro. Informe company_id para executar a sincronização."
                ) from exc

            fallback_ok = False
            for filter_param in company_param_candidates:
                try:
                    data_fb = client.request_json("GET", path, params={filter_param: company_id})
                    items_fb, _ = _extract_items(data_fb)
                    rows.extend(_unwrap_user_record(x) for x in items_fb)
                    logger.info(
                        "softdesk_users_sync.filter_fallback_used",
                        extra={"filter_param": filter_param, "company_id": company_id},
                    )
                    fallback_ok = True
                    break
                except SoftdeskAPIError:
                    continue
            if not fallback_ok:
                raise RuntimeError(
                    "A API de usuários Softdesk retornou 404 sem filtro. "
                    "Ajuste SOFTDESK_USUARIOS_COMPANY_PARAM no .env com o nome correto do parâmetro "
                    "(ex.: company_id, tenant, empresa)."
                ) from exc
            break

        rows.extend(_unwrap_user_record(x) for x in items)

        if next_page is not None:
            page = next_page
            continue
        if not auto_next or not items:
            break
        page += 1

    return rows


def sync_softdesk_users_to_userprofile_by_email(
    *,
    softdesk_client_code: str,
) -> dict[str, Any]:
    """
    Busca usuários no Softdesk (filtro ``cliente``) e atualiza ``user_profiles``.

    Gravação **somente via PostgreSQL** (psycopg + SQL), sem ORM Django.

    - Campo **codigo** (JSON) → ``id_softdesk``.
    - Campo **codigo_integracao** (JSON) → igual a ``user_profiles.user_id``.
    """
    softdesk_client = (softdesk_client_code or "").strip()
    if not softdesk_client:
        raise ValueError("softdesk_client_code é obrigatório.")
    if "conversys" not in settings.DATABASES:
        raise RuntimeError("Configure CONVERSYS_POSTGRES_DB para sincronizar usuários Softdesk.")

    profile_table = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_TABLE", "user_profiles") or ""
    ).strip()
    if not profile_table or not _TABLE_RE.match(profile_table):
        raise ValueError("CONVERSYS_SOFTDESK_USERPROFILE_TABLE inválido.")

    softdesk_id_col = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_SOFTDESK_ID_COLUMN", "id_softdesk") or ""
    ).strip()
    user_id_col = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_USER_ID_COLUMN", "user_id") or ""
    ).strip()
    if not softdesk_id_col or not _TABLE_RE.match(softdesk_id_col):
        raise ValueError("CONVERSYS_SOFTDESK_USERPROFILE_SOFTDESK_ID_COLUMN inválido.")
    if not user_id_col or not _TABLE_RE.match(user_id_col):
        raise ValueError("CONVERSYS_SOFTDESK_USERPROFILE_USER_ID_COLUMN inválido.")

    # ``codigo`` no JSON = id Softdesk (gravar em id_softdesk).
    source_softdesk_code_fields = _csv_candidates(
        getattr(settings, "SOFTDESK_USUARIO_SOFTDESK_CODE_FIELDS", ""),
        fallback="codigo,Código,código,Codigo,code",
    )
    # ``codigo_integracao`` no JSON = user_id em user_profiles.
    source_integration_code_fields = _csv_candidates(
        getattr(settings, "SOFTDESK_USUARIO_INTEGRATION_CODE_FIELDS", ""),
        fallback="codigo_integracao,codigoIntegracao,codigointegracao,integracao_codigo,integration_code",
    )
    rows = fetch_softdesk_user_rows(company_id=softdesk_client)
    logger.info(
        "softdesk_users_sync.integration_batch_start softdesk_client=%s total_api=%s "
        "campos_codigo=%s campos_codigo_integracao=%s",
        softdesk_client,
        len(rows),
        source_softdesk_code_fields,
        source_integration_code_fields,
    )

    qn = connections["conversys"].ops.quote_name
    profile_schema_hint = (
        getattr(settings, "CONVERSYS_SOFTDESK_USERPROFILE_TABLE_SCHEMA", "").strip()
        or getattr(settings, "CONVERSYS_USERPROFILE_TABLE_SCHEMA", "").strip()
        or None
    )

    updated = 0
    unchanged = 0
    not_found = 0
    skipped = 0
    errors: list[str] = []

    # Uma transação no servidor PostgreSQL; savepoint por linha para não abortar o lote.
    with _conversys_postgres_connect() as pg_conn:
        with pg_conn.cursor() as cursor:
            profile_cols, ps_s, ps_r = _table_columns(
                cursor,
                profile_table,
                using="conversys",
                schema_hint=profile_schema_hint,
                candidates=_profile_table_candidates(profile_table),
            )
            if not profile_cols or not ps_r:
                raise RuntimeError(
                    f"Tabela de perfil «{profile_table}» não encontrada no PostgreSQL (conversys)."
                )
            if softdesk_id_col not in profile_cols:
                raise RuntimeError(f"Coluna {softdesk_id_col!r} não existe em {ps_s}.{ps_r}.")
            if user_id_col not in profile_cols:
                raise RuntimeError(f"Coluna {user_id_col!r} não existe em {ps_s}.{ps_r}.")

            profile_ref = _qualified_table(qn, ps_s, ps_r)

            for idx, item in enumerate(rows):
                json_keys = sorted(str(k) for k in item.keys())[:40]
                softdesk_code = _normalize_softdesk_id(
                    _first_present(item, source_softdesk_code_fields)
                )
                integration_code = _normalize_match(
                    _first_present(item, source_integration_code_fields)
                )
                if softdesk_code is None or integration_code is None:
                    skipped += 1
                    miss_codigo = softdesk_code is None
                    miss_integracao = integration_code is None
                    logger.info(
                        "softdesk_users_sync.integration_row idx=%s status=skipped "
                        "reason=missing_fields miss_codigo=%s miss_codigo_integracao=%s "
                        "codigo=%r codigo_integracao=%r json_keys=%s",
                        idx,
                        miss_codigo,
                        miss_integracao,
                        softdesk_code,
                        integration_code,
                        json_keys,
                    )
                    continue

                sp = f"sdusr_{idx}"
                try:
                    cursor.execute(f"SAVEPOINT {sp}")
                    cursor.execute(
                        f"""
                        UPDATE {profile_ref}
                        SET {qn(softdesk_id_col)} = %s
                        WHERE {qn(user_id_col)} = %s
                          AND {qn(softdesk_id_col)} IS DISTINCT FROM %s
                        """,
                        [softdesk_code, integration_code, softdesk_code],
                    )
                    if cursor.rowcount > 0:
                        updated += cursor.rowcount
                        logger.info(
                            "softdesk_users_sync.integration_row idx=%s status=updated "
                            "codigo=%r codigo_integracao=%r rowcount=%s table=%s.%s",
                            idx,
                            softdesk_code,
                            integration_code,
                            cursor.rowcount,
                            ps_s,
                            ps_r,
                        )
                        cursor.execute(f"RELEASE SAVEPOINT {sp}")
                        continue

                    cursor.execute(
                        f"""
                        SELECT {qn(softdesk_id_col)}
                        FROM {profile_ref}
                        WHERE {qn(user_id_col)} = %s
                        LIMIT 1
                        """,
                        [integration_code],
                    )
                    row = cursor.fetchone()
                    if row is None:
                        not_found += 1
                        logger.info(
                            "softdesk_users_sync.integration_row idx=%s status=not_found "
                            "codigo=%r codigo_integracao=%r (sem linha em user_profiles)",
                            idx,
                            softdesk_code,
                            integration_code,
                        )
                    else:
                        unchanged += 1
                        logger.info(
                            "softdesk_users_sync.integration_row idx=%s status=unchanged "
                            "codigo=%r codigo_integracao=%r id_softdesk_atual=%r "
                            "(já igual ao codigo ou sem alteração)",
                            idx,
                            softdesk_code,
                            integration_code,
                            row[0],
                        )
                    cursor.execute(f"RELEASE SAVEPOINT {sp}")
                except Exception as exc:  # noqa: BLE001
                    cursor.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                    skipped += 1
                    logger.exception(
                        "softdesk_users_sync.integration_row_failed idx=%s codigo=%r codigo_integracao=%r",
                        idx,
                        softdesk_code,
                        integration_code,
                    )
                    errors.append(
                        f"codigo_integracao={integration_code!r}, codigo={softdesk_code!r}: {exc}"[
                            :400
                        ]
                    )

    logger.info(
        "softdesk_users_sync.integration_batch_end softdesk_client=%s total_api=%s "
        "updated=%s unchanged=%s not_found=%s skipped=%s errors=%s",
        softdesk_client,
        len(rows),
        updated,
        unchanged,
        not_found,
        skipped,
        len(errors),
    )

    return {
        "ok": True,
        "softdesk_client_code": softdesk_client,
        "total_api": len(rows),
        "updated": updated,
        "unchanged": unchanged,
        "not_found": not_found,
        "skipped": skipped,
        "errors_sample": errors[:15],
    }


@transaction.atomic(using="conversys")
def sync_softdesk_users_to_userprofile(company_id: str | None = None) -> dict[str, Any]:
    """
    Atualiza ``CONVERSYS_USERPROFILE_TABLE`` com ``codigo_usuario_softdesk``.
    """
    if "conversys" not in settings.DATABASES:
        raise RuntimeError("Configure CONVERSYS_POSTGRES_DB para sincronizar usuários Softdesk.")

    profile_table = (getattr(settings, "CONVERSYS_USERPROFILE_TABLE", "userprofiles") or "").strip()
    if not profile_table or not _TABLE_RE.match(profile_table):
        raise ValueError("CONVERSYS_USERPROFILE_TABLE inválido (ex.: userprofiles).")

    softdesk_id_col = (getattr(settings, "CONVERSYS_USER_COL_SOFTDESK_ID", "codigo_usuario_softdesk") or "").strip()
    match_col = (
        getattr(
            settings,
            "CONVERSYS_USER_COL_SOFTDESK_MATCH",
            getattr(settings, "CONVERSYS_USER_COL_SAP_INTERNAL", "codigo_usuario_sap"),
        )
        or ""
    ).strip()
    if not softdesk_id_col or not _TABLE_RE.match(softdesk_id_col):
        raise ValueError("CONVERSYS_USER_COL_SOFTDESK_ID inválido.")
    if not match_col or not _TABLE_RE.match(match_col):
        raise ValueError("CONVERSYS_USER_COL_SOFTDESK_MATCH inválido.")

    source_id_fields = _csv_candidates(
        getattr(settings, "SOFTDESK_USUARIO_ID_FIELDS", ""),
        fallback="id,id_usuario,codigo_usuario_softdesk,codigo_usuario,codigo",
    )
    source_match_fields = _csv_candidates(
        getattr(settings, "SOFTDESK_USUARIO_MATCH_FIELDS", ""),
        fallback="codigo_usuario_sap,codigo_usuario,internal_key,InternalKey,user_code,UserCode,username,login,email,eMail",
    )

    rows = fetch_softdesk_user_rows(company_id=company_id)
    conn = connections["conversys"]
    qn = conn.ops.quote_name

    updated = 0
    unchanged = 0
    not_found = 0
    skipped = 0
    errors: list[str] = []

    profile_schema_hint = getattr(settings, "CONVERSYS_USERPROFILE_TABLE_SCHEMA", "").strip() or None
    with conn.cursor() as cursor:
        profile_cols, ps_s, ps_r = _table_columns(
            cursor,
            profile_table,
            using="conversys",
            schema_hint=profile_schema_hint,
            candidates=_profile_table_candidates(profile_table),
        )
        if not profile_cols or not ps_r:
            raise RuntimeError(
                f"Tabela de perfil «{profile_table}» não encontrada no PostgreSQL (conversys). "
                "Ajuste CONVERSYS_USERPROFILE_TABLE/CONVERSYS_USERPROFILE_TABLE_SCHEMA."
            )
        if softdesk_id_col not in profile_cols:
            raise RuntimeError(
                f"Coluna {softdesk_id_col!r} não existe em {ps_s}.{ps_r}. "
                "Ajuste CONVERSYS_USER_COL_SOFTDESK_ID."
            )
        if match_col not in profile_cols:
            raise RuntimeError(
                f"Coluna de match {match_col!r} não existe em {ps_s}.{ps_r}. "
                "Ajuste CONVERSYS_USER_COL_SOFTDESK_MATCH."
            )

        profile_ref = _qualified_table(qn, ps_s, ps_r)

        for item in rows:
            sid_raw = _first_present(item, source_id_fields)
            match_raw = _first_present(item, source_match_fields)
            sid = _normalize_softdesk_id(sid_raw)
            match = _normalize_match(match_raw)

            if sid is None or match is None:
                skipped += 1
                continue

            savepoint_id = transaction.savepoint(using="conversys")
            try:
                cursor.execute(
                    f"""
                    UPDATE {profile_ref}
                    SET {qn(softdesk_id_col)} = %s
                    WHERE {qn(match_col)} = %s
                      AND {qn(softdesk_id_col)} IS DISTINCT FROM %s
                    """,
                    [sid, match, sid],
                )
                if cursor.rowcount > 0:
                    updated += cursor.rowcount
                    transaction.savepoint_commit(savepoint_id, using="conversys")
                    continue

                cursor.execute(
                    f"SELECT {qn(softdesk_id_col)} FROM {profile_ref} WHERE {qn(match_col)} = %s LIMIT 1",
                    [match],
                )
                row = cursor.fetchone()
                if row is None:
                    not_found += 1
                else:
                    unchanged += 1
                transaction.savepoint_commit(savepoint_id, using="conversys")
            except Exception as exc:  # noqa: BLE001
                transaction.savepoint_rollback(savepoint_id, using="conversys")
                skipped += 1
                logger.exception(
                    "softdesk_users_sync.row_failed",
                    extra={"match": str(match), "softdesk_id": str(sid)},
                )
                errors.append(f"match={match!r}, softdesk_id={sid!r}: {exc}"[:400])

    logger.info(
        "softdesk_users_sync.done",
        extra={
            "company_id": company_id or "",
            "total_api": len(rows),
            "updated": updated,
            "unchanged": unchanged,
            "not_found": not_found,
            "skipped": skipped,
        },
    )
    return {
        "ok": True,
        "company_id": (company_id or "").strip(),
        "total_api": len(rows),
        "updated": updated,
        "unchanged": unchanged,
        "not_found": not_found,
        "skipped": skipped,
        "profile_table_resolved": f"{ps_s}.{ps_r}",
        "match_column": match_col,
        "softdesk_id_column": softdesk_id_col,
        "errors_sample": errors[:15],
    }
