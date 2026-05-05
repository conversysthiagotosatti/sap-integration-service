"""

Integração NF de entrada → PostgreSQL do Conversys (alias Django ``conversys``).



Lê o JSON salvo na importação (payload OData da nota), achata **apenas valores escalares**

(ignora ``DocumentLines`` e outros objetos/listas), cruza com as colunas reais da tabela

(introspecção ``pg_attribute``) e grava na tabela destino.



No destino: **PK** = ``id``. Identificador SAP = **DocEntry** (``CONVERSYS_NF_ENTRADA_DOC_ENTRY_COLUMN``).

Se existir coluna de tenant, o ``company_id`` do painel entra nela. **Persistência:** ``SELECT`` por ``doc_entry`` (+ tenant se houver), depois ``UPDATE … WHERE id`` ou ``INSERT`` (``id`` serial); **não** usa ``ON CONFLICT`` em outras colunas.

"""

from __future__ import annotations



import json

import logging

import os

import re

import uuid

from datetime import date, datetime, time

from decimal import Decimal

from typing import Any



from django.conf import settings

from django.db import DatabaseError, connections, transaction

from django.utils import timezone



from integrations.models import PurchaseInvoiceImport



logger = logging.getLogger(__name__)



_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Chaves raiz do JSON SAP; ``@odata.etag`` vira ``odata_etag`` no flatten.

_PAYLOAD_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")





def conversys_nf_entrada_integration_ready() -> bool:

    if "conversys" not in settings.DATABASES:

        return False

    t = (getattr(settings, "CONVERSYS_NF_ENTRADA_TABLE", "") or "").strip()

    return bool(t and _TABLE_RE.match(t))





def conversys_nf_entrada_env_flags() -> dict[str, bool]:

    """Diagnóstico para o painel (botão Integrar)."""

    t = (getattr(settings, "CONVERSYS_NF_ENTRADA_TABLE", "") or "").strip()

    sch = (getattr(settings, "CONVERSYS_NF_ENTRADA_TABLE_SCHEMA", "") or "").strip()

    schema_ok = (not sch) or bool(_TABLE_RE.match(sch))

    table_ok = bool(t and _TABLE_RE.match(t))

    return {

        "conversys_db": "conversys" in settings.DATABASES,

        "target_table": table_ok and schema_ok,

    }





def _qualified_table(qn: Any, schema: str, rel: str) -> str:

    sch = (schema or "").strip()

    if sch and sch not in ("pg_catalog", "information_schema") and _TABLE_RE.match(sch):

        return f"{qn(sch)}.{qn(rel)}"

    return qn(rel)





def _list_pg_columns(cursor: Any, schema: str, table: str) -> list[str]:

    sch = (schema or "").strip() or "public"

    cursor.execute(

        """

        SELECT a.attname::text

        FROM pg_attribute a

        JOIN pg_class c ON a.attrelid = c.oid

        JOIN pg_namespace n ON c.relnamespace = n.oid

        WHERE n.nspname = %s AND lower(c.relname) = lower(%s)

          AND a.attnum > 0 AND NOT a.attisdropped

        ORDER BY a.attnum

        """,

        [sch, table],

    )

    return [str(r[0]) for r in cursor.fetchall()]





def _resolve_ci(name: str, pg_cols: list[str]) -> str | None:

    nl = name.lower()

    for c in pg_cols:

        if c.lower() == nl:

            return c

    return None



def _split_column_spec(raw: str | None, default: str) -> list[str]:

    s = (raw or default).strip() or default

    return [p.strip() for p in s.split(",") if p.strip()]



def _resolve_first_ci(names: list[str], pg_cols: list[str]) -> str | None:

    for name in names:

        c = _resolve_ci(name, pg_cols)

        if c:

            return c

    return None



def _camel_to_snake(name: str) -> str:

    if not name or not name.strip():

        return name

    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)

    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)

    return s2.replace("__", "_").lower()



def _resolve_payload_scalar_key(k: str, pg_cols: list[str]) -> str | None:

    col = _resolve_ci(k, pg_cols)

    if col:

        return col

    snake = _camel_to_snake(k)

    if snake and snake != k.lower():

        return _resolve_ci(snake, pg_cols)

    return None



def _nf_entrada_tenant_column_candidates() -> list[str]:

    raw = getattr(settings, "CONVERSYS_NF_ENTRADA_TENANT_COLUMN", "company_id")

    names = _split_column_spec(str(raw or ""), "company_id")

    env_raw = os.environ.get("CONVERSYS_NF_ENTRADA_TENANT_COLUMN")

    explicit_id_only = (

        env_raw is not None

        and str(env_raw).strip() == "id"

        and len(names) == 1

        and names[0].lower() == "id"

    )

    if len(names) == 1 and names[0].lower() == "id" and not explicit_id_only:

        # ``id`` costuma ser PK; UNIQUE SAP é (company_id, doc_entry). Só ``=id`` no .env força coluna id.

        names = list(

            dict.fromkeys(

                ["company_id", "sap_company_id", "tenant_id", "id"],

            )

        )

    return names



_TENANT_FALLBACK_SPECS = [

    "empresa_id",

    "client_id",

    "branch_id",

    "bpl_id",

    "filial_id",

    "codigo_empresa",

    "cod_empresa",

    "subsidiary_id",

    "company_id",

    "sap_company_id",

    "tenant_id",

    "id",

]



def _nf_entrada_merge_tenant_candidates(base: list[str], pg_cols: list[str]) -> list[str]:

    """Ordena por ``base`` e acrescenta nomes conhecidos que existam em ``pg_cols`` (coluna de tenant opcional)."""

    out: list[str] = []

    seen: set[str] = set()

    for name in base:

        c = _resolve_ci(name, pg_cols)

        if c and c.lower() not in seen:

            seen.add(c.lower())

            out.append(c)

    for name in _TENANT_FALLBACK_SPECS:

        c = _resolve_ci(name, pg_cols)

        if c and c.lower() not in seen:

            seen.add(c.lower())

            out.append(c)

    return out



def _nf_entrada_doc_entry_column_candidates() -> list[str]:

    raw = getattr(settings, "CONVERSYS_NF_ENTRADA_DOC_ENTRY_COLUMN", "DocEntry")

    names = _split_column_spec(str(raw or ""), "DocEntry")

    if len(names) == 1 and names[0].lower() == "docentry":

        names = list(

            dict.fromkeys(names + ["doc_entry", "docentry", "sap_doc_entry"])

        )

    return names







def _nf_entrada_persist_by_pk_id_lookup(

    cursor: Any,

    qual: str,

    qn: Any,

    pg_cols: list[str],

    to_write: dict[str, Any],

    *,

    id_pk: str,

    doc_col: str,

    tenant_col: str | None,

) -> None:

    """Localiza linha por ``doc_col`` (+ tenant opcional); atualiza por PK ``id`` ou ``INSERT`` sem ``id``."""

    where_sql = [f"{qn(doc_col)} = %s"]

    w_params: list[Any] = [to_write[doc_col]]

    if tenant_col:

        where_sql.append(f"{qn(tenant_col)} = %s")

        w_params.append(to_write[tenant_col])

    cursor.execute(

        f"SELECT {qn(id_pk)} FROM {qual} WHERE " + " AND ".join(where_sql) + " LIMIT 1",

        w_params,

    )

    found_row = cursor.fetchone()

    cols_set = [c for c in sorted(to_write.keys()) if c.lower() != id_pk.lower()]

    if found_row:

        pk_val = found_row[0]

        if cols_set:

            set_sql = ", ".join(f"{qn(c)} = %s" for c in cols_set)

            cursor.execute(

                f"UPDATE {qual} SET {set_sql} WHERE {qn(id_pk)} = %s",

                [to_write[c] for c in cols_set] + [pk_val],

            )

        else:

            touch = _resolve_first_ci(["updated_at", "atualizado_em"], pg_cols)

            if touch:

                cursor.execute(

                    f"UPDATE {qual} SET {qn(touch)} = %s WHERE {qn(id_pk)} = %s",

                    [timezone.now(), pk_val],

                )

        return

    insert_cols = [c for c in sorted(to_write.keys()) if c.lower() != id_pk.lower()]

    if not insert_cols:

        return

    quoted = [qn(c) for c in insert_cols]

    ph = ", ".join(["%s"] * len(insert_cols))

    cursor.execute(

        f"INSERT INTO {qual} ({', '.join(quoted)}) VALUES ({ph})",

        [to_write[c] for c in insert_cols],

    )





def _sap_scalar_flatten(payload: dict[str, Any]) -> dict[str, Any]:

    out: dict[str, Any] = {}

    for k, v in payload.items():

        if not isinstance(k, str):

            continue

        if k.startswith("@"):

            alias = k[1:].replace(".", "_")

            if _PAYLOAD_KEY_RE.match(alias) and not isinstance(v, (dict, list)):

                out[alias] = v

            continue

        if not _PAYLOAD_KEY_RE.match(k):

            continue

        if isinstance(v, (dict, list)):

            continue

        out[k] = v

    return out



def _pg_column_typenames(cursor: Any, schema: str, table: str) -> dict[str, str]:

    """Mapeia ``attname`` (minúsculo) → ``pg_type.typname`` (minúsculo) para todas as colunas da tabela."""

    sch = (schema or "").strip() or "public"

    cursor.execute(

        """

        SELECT a.attname::text, t.typname::text

        FROM pg_attribute a

        JOIN pg_class c ON a.attrelid = c.oid

        JOIN pg_namespace n ON c.relnamespace = n.oid

        JOIN pg_type t ON a.atttypid = t.oid

        WHERE n.nspname = %s AND lower(c.relname) = lower(%s)

          AND a.attnum > 0 AND NOT a.attisdropped

        """,

        [sch, table],

    )

    return {str(r[0]).lower(): str(r[1]).lower() for r in cursor.fetchall()}



def _is_number_like(value: Any) -> bool:

    if isinstance(value, bool):

        return False

    if isinstance(value, (int, float, Decimal)):

        return True

    return False



def _pg_type_is_temporal(typname: str) -> bool:

    t = (typname or "").lower()

    return (

        "timestamp" in t

        or t == "timestamptz"

        or t == "date"

        or t in ("time", "timetz")

    )



def _pg_type_is_numeric_scalar(typname: str) -> bool:

    t = (typname or "").lower()

    return t in (

        "int2",

        "int4",

        "int8",

        "float4",

        "float8",

        "numeric",

        "money",

        "oid",

    )



def _value_incompatible_with_pg_type(value: Any, typname: str) -> bool:

    """Evita p.ex. ``PaidToDate`` (valor SAP numérico) mapeado para ``paid_to_date`` (timestamptz)."""

    if value is None:

        return False

    t = (typname or "").lower()

    if _pg_type_is_temporal(t):

        if isinstance(value, (datetime, date, time)):

            return False

        if isinstance(value, bool) or _is_number_like(value):

            return True

        return False

    if _pg_type_is_numeric_scalar(t):

        if isinstance(value, (datetime, date, time)):

            return True

        return False

    return False



def _nf_entrada_prune_incompatible_pg_values(

    to_write: dict[str, Any],

    col_types: dict[str, str],

) -> None:

    for key in list(to_write.keys()):

        typ = col_types.get(key.lower())

        if not typ:

            continue

        val = to_write[key]

        if _value_incompatible_with_pg_type(val, typ):

            del to_write[key]

            logger.debug(

                "conversys.nf_entrada.pruned_type_mismatch",

                extra={"column": key, "pg_typname": typ, "value_type": type(val).__name__},

            )



def _nf_entrada_fill_attnotnull_defaults(

    cursor: Any,

    schema: str,

    table: str,

    pg_cols: list[str],

    to_write: dict[str, Any],

    *,

    id_pk: str,

) -> None:

    """Preenche colunas NOT NULL sem DEFAULT ausentes ou nulas (tipos comuns do Postgres)."""

    sch = (schema or "").strip() or "public"

    cursor.execute(

        """

        SELECT a.attname::text, t.typname::text

        FROM pg_attribute a

        JOIN pg_class c ON a.attrelid = c.oid

        JOIN pg_namespace n ON c.relnamespace = n.oid

        JOIN pg_type t ON a.atttypid = t.oid

        WHERE n.nspname = %s AND lower(c.relname) = lower(%s)

          AND a.attnum > 0 AND NOT a.attisdropped

          AND a.attnotnull AND NOT a.atthasdef

        """,

        [sch, table],

    )

    for attname, typname in cursor.fetchall():

        if attname.lower() == id_pk.lower():

            continue

        key = next((c for c in pg_cols if c.lower() == attname.lower()), attname)

        if key in to_write and to_write[key] is not None:

            continue

        nt = (typname or "").lower()

        if nt in ("int2", "int4", "int8", "float4", "float8", "numeric", "oid", "money"):

            to_write[key] = 0

        elif nt == "bool":

            to_write[key] = False

        elif nt in ("date",):

            to_write[key] = timezone.now().date()

        elif "timestamp" in nt:

            to_write[key] = timezone.now()

        elif nt in ("json", "jsonb"):

            to_write[key] = json.dumps({})

        elif nt == "uuid":

            to_write[key] = str(uuid.uuid4())

        else:

            to_write[key] = ""





def push_purchase_invoice_nf_entrada(

    row: PurchaseInvoiceImport,

    *,

    client_company_id: str,

) -> dict[str, Any]:

    """

    Gravação dinâmica: colunas = interseção (JSON escalares × colunas da tabela); localiza por DocEntry (+ tenant), atualiza por PK ``id`` ou insere.

    """

    cid = (client_company_id or "").strip()

    if not cid:

        return {

            "ok": False,

            "http_status": None,

            "detail": "company_id do formulário é obrigatório para integrar.",

        }

    if cid != (row.company_id or "").strip():

        return {

            "ok": False,

            "http_status": None,

            "detail": "company_id do formulário não corresponde ao tenant desta NF.",

        }



    if "conversys" not in settings.DATABASES:

        return {

            "ok": False,

            "http_status": None,

            "detail": "Banco Conversys não configurado: defina CONVERSYS_POSTGRES_DB no .env.",

        }



    rel = (getattr(settings, "CONVERSYS_NF_ENTRADA_TABLE", "") or "").strip()

    if not rel or not _TABLE_RE.match(rel):

        return {

            "ok": False,

            "http_status": None,

            "detail": "Defina CONVERSYS_NF_ENTRADA_TABLE no .env (ex.: financeiro_purchaseinvoice).",

        }



    schema = (getattr(settings, "CONVERSYS_NF_ENTRADA_TABLE_SCHEMA", "") or "").strip()

    if schema and not _TABLE_RE.match(schema):

        return {

            "ok": False,

            "http_status": None,

            "detail": "CONVERSYS_NF_ENTRADA_TABLE_SCHEMA inválido (apenas letras, números e _).",

        }



    tenant_base = _nf_entrada_tenant_column_candidates()

    doc_candidates = _nf_entrada_doc_entry_column_candidates()



    path = row.absolute_json_path()

    if not path.is_file():

        return {"ok": False, "http_status": None, "detail": "Arquivo JSON da NF não encontrado no disco."}



    try:

        raw = path.read_text(encoding="utf-8")

        sap_payload = json.loads(raw)

    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:

        return {"ok": False, "http_status": None, "detail": f"Falha ao ler JSON local: {exc}"}



    if not isinstance(sap_payload, dict):

        return {"ok": False, "http_status": None, "detail": "JSON da NF não é um objeto na raiz."}



    flat = _sap_scalar_flatten(sap_payload)



    conn = connections["conversys"]

    qn = conn.ops.quote_name

    qual = _qualified_table(qn, schema, rel)



    id_col: str | None = None

    de_col = ""

    id_pk_col = ""



    try:

        with transaction.atomic(using="conversys"):

            with conn.cursor() as cursor:

                pg_cols = _list_pg_columns(cursor, schema, rel)

                if not pg_cols:

                    return {

                        "ok": False,

                        "http_status": None,

                        "detail": f"Tabela «{rel}» não encontrada no schema «{schema or 'public'}» do banco conversys.",

                    }



                tenant_merged = _nf_entrada_merge_tenant_candidates(tenant_base, pg_cols)

                id_col = tenant_merged[0] if tenant_merged else None

                de_col = _resolve_first_ci(doc_candidates, pg_cols) or ""

                if not de_col:

                    sample = ", ".join(pg_cols[:40])

                    if len(pg_cols) > 40:

                        sample += ", …"

                    return {

                        "ok": False,

                        "http_status": None,

                        "detail": (

                            "Coluna de documento SAP ausente na tabela (tentativas: "

                            f"{', '.join(doc_candidates)}). Defina CONVERSYS_NF_ENTRADA_DOC_ENTRY_COLUMN. "

                            f"Colunas na tabela: {sample}."

                        ),

                    }



                to_write: dict[str, Any] = {}

                for k, v in flat.items():

                    if isinstance(v, (dict, list)):

                        continue

                    col = _resolve_payload_scalar_key(k, pg_cols)

                    if col and v is not None:

                        to_write[col] = v



                if id_col:

                    to_write[id_col] = cid

                to_write[de_col] = row.doc_entry



                ms_col = _resolve_ci("micro_sap_import_id", pg_cols)

                if ms_col:

                    to_write[ms_col] = row.pk



                ut_col = _resolve_ci("updated_at", pg_cols)

                if ut_col and ut_col not in to_write:

                    to_write[ut_col] = timezone.now()



                id_pk_col = _resolve_ci("id", pg_cols)

                if not id_pk_col:

                    return {

                        "ok": False,

                        "http_status": None,

                        "detail": "A tabela destino precisa da coluna «id» (chave primária) para gravar a NF.",

                    }



                col_types = _pg_column_typenames(cursor, schema, rel)

                _nf_entrada_prune_incompatible_pg_values(to_write, col_types)

                _nf_entrada_fill_attnotnull_defaults(

                    cursor, schema, rel, pg_cols, to_write, id_pk=id_pk_col

                )



                _nf_entrada_persist_by_pk_id_lookup(

                    cursor,

                    qual,

                    qn,

                    pg_cols,

                    to_write,

                    id_pk=id_pk_col,

                    doc_col=de_col,

                    tenant_col=id_col,

                )



    except DatabaseError as exc:

        logger.exception(

            "conversys.nf_entrada.db_failed",

            extra={"table": rel, "doc_entry": row.doc_entry, "company_id": cid},

        )

        hint = " Tipos e nomes de colunas; gravação por PK «id» (SELECT por doc_entry + tenant opcional)."


        return {"ok": False, "http_status": None, "detail": f"{exc}{hint}"[:2000]}



    return {

        "ok": True,

        "http_status": None,

        "detail": (

            f"NF gravada no PostgreSQL Conversys ({qual}) — {id_pk_col} + {de_col}={row.doc_entry}, {len(to_write)} coluna(s)."

        ),

    }


