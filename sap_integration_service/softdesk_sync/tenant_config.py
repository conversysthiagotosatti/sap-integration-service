from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.db import connections

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SoftdeskTenant:
    cliente_id: int | None = None
    cliente_nome: str = ""
    codigo_integracao: str = ""
    hash_api: str = ""
    cliente_helpdesk_id: int | None = None
    cliente_helpdesk_nome: str = ""
    source: str = ""

    @property
    def softdesk_cliente_codigo(self) -> str:
        return self.codigo_integracao or (str(self.cliente_id) if self.cliente_id else "")

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "cliente_id": self.cliente_id,
            "cliente_nome": self.cliente_nome,
            "codigo_integracao": self.codigo_integracao,
            "cliente_helpdesk_id": self.cliente_helpdesk_id,
            "cliente_helpdesk_nome": self.cliente_helpdesk_nome,
            "has_hash_api": bool(self.hash_api),
        }


def _param_case(name: str) -> str:
    return f"MAX(CASE WHEN pc.nome = '{name}' THEN pc.valor ELSE NULL END)"


def resolve_softdesk_tenant(identifier: str | int | None) -> SoftdeskTenant | None:
    ident = str(identifier or "").strip()
    if not ident or "conversys" not in settings.DATABASES:
        return None

    try:
        with connections["conversys"].cursor() as cursor:
            cursor.execute(
                f"""
                SELECT
                    c.id,
                    c.nome,
                    c.codigo_integracao,
                    {_param_case("SOFTDESK_HASH_API")} AS hash_api
                FROM clientes_cliente c
                LEFT JOIN parametro_parametrocliente pc ON pc.cliente_id = c.id
                WHERE c.codigo_integracao::text = %s OR c.id::text = %s
                GROUP BY c.id, c.nome, c.codigo_integracao
                ORDER BY CASE WHEN c.codigo_integracao::text = %s THEN 0 ELSE 1 END, c.id
                LIMIT 1
                """,
                [ident, ident, ident],
            )
            row = cursor.fetchone()
            if not row:
                return None

            cliente_id = int(row[0])
            cliente_nome = str(row[1] or "")
            codigo_integracao = str(row[2] or "").strip()
            hash_api = str(row[3] or "").strip()

            hrow = None
            source = "clientes_cliente"
            # Prefer the Softdesk integration code. Some environments have a newer
            # helper row linked by cliente_conversys_id, but chamados must point to
            # the helpdesk client that carries the Softdesk codigo_integracao.
            if codigo_integracao:
                cursor.execute(
                    """
                    SELECT id, razao_social, nome_fantasia, codigo_integracao
                    FROM helpdesk_clientehelpdesk
                    WHERE codigo_integracao::text = %s
                    ORDER BY id
                    LIMIT 1
                    """,
                    [codigo_integracao],
                )
                hrow = cursor.fetchone()
                source = "codigo_integracao"
            if not hrow:
                cursor.execute(
                    """
                    SELECT id, razao_social, nome_fantasia, codigo_integracao
                    FROM helpdesk_clientehelpdesk
                    WHERE cliente_conversys_id = %s
                    ORDER BY id
                    LIMIT 1
                    """,
                    [cliente_id],
                )
                hrow = cursor.fetchone()
                source = "cliente_conversys_id"

            return SoftdeskTenant(
                cliente_id=cliente_id,
                cliente_nome=cliente_nome,
                codigo_integracao=codigo_integracao,
                hash_api=hash_api,
                cliente_helpdesk_id=int(hrow[0]) if hrow else None,
                cliente_helpdesk_nome=str((hrow[2] or hrow[1]) if hrow else ""),
                source=source if hrow else "clientes_cliente",
            )
    except Exception:
        logger.exception("softdesk.tenant.resolve_failed", extra={"identifier": ident})
        return None


def hash_api_for_identifier(identifier: str | int | None) -> str:
    tenant = resolve_softdesk_tenant(identifier)
    return tenant.hash_api if tenant else ""


def softdesk_cliente_codigo(identifier: str | int | None) -> str:
    tenant = resolve_softdesk_tenant(identifier)
    if tenant and tenant.softdesk_cliente_codigo:
        return tenant.softdesk_cliente_codigo
    return str(identifier or "").strip()
