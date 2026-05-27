from __future__ import annotations

import json
import logging
import time
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.paginator import InvalidPage, Paginator
from django.db import connections
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.generic import TemplateView

from historico_sap.models import DepartamentoSap, UsuarioSap
from integrations.departments_sync import sync_departments
from integrations.models import PurchaseInvoiceImport
from integrations.purchase_invoice_conversys import (
    conversys_nf_entrada_env_flags,
    conversys_nf_entrada_integration_ready,
    push_purchase_invoice_nf_entrada,
)
from integrations.purchase_invoices_sync import sync_purchase_invoices
from integrations.softdesk_users_sync import (
    fetch_softdesk_usuario_import_preview,
    fetch_user_profiles_table_preview,
    match_softdesk_import_emails_to_conversys_users,
    match_softdesk_payload_emails_to_conversys_users,
    persist_softdesk_usuario_api_payload,
    sync_softdesk_import_to_userprofile_via_email_assoc,
    sync_softdesk_users_to_userprofile,
    sync_softdesk_users_to_userprofile_by_email,
)
from integrations.users_conversys_sync import sync_usuario_sap_to_conversys_users
from integrations.users_sync import sync_users
from logs.models import SapIntegrationLog
from sap_queue.models import SapQueue
from softdesk_sync.chamados_por_cliente import codigos_from_chamados_payload, sync_chamados_por_lista_dossie
from softdesk_sync.models import SoftdeskUltimosChamadosRun
from softdesk_sync.ultimos_chamados_sync import run_ultimos_chamados_sync, ultimos_api_url
from softdesk_sync.client import SoftdeskAPIClient
from softdesk_sync.dossie import fetch_dossie
from softdesk_sync.dossie_sync import sync_chamado_from_dossie
from softdesk_sync.sync_dashboard import load_sync_table_chamados
from softdesk_sync.tenant_config import resolve_softdesk_tenant, softdesk_cliente_codigo

logger = logging.getLogger(__name__)

PURCHASE_IMPORTS_PER_PAGE = 20


def _softdesk_client_options(limit: int = 300) -> list[dict[str, object]]:
    if "conversys" not in settings.DATABASES:
        return []
    try:
        with connections["conversys"].cursor() as cursor:
            cursor.execute(
                """
                SELECT
                    c.id,
                    c.nome,
                    c.codigo_integracao,
                    hp.id AS helpdesk_id,
                    hp.codigo_integracao AS helpdesk_codigo_integracao,
                    COALESCE(hp.nome_fantasia, hp.razao_social) AS helpdesk_nome,
                    CASE WHEN ph.valor IS NULL OR ph.valor = '' THEN false ELSE true END AS has_hash
                FROM clientes_cliente c
                LEFT JOIN parametro_parametrocliente ph
                  ON ph.cliente_id = c.id AND ph.nome = 'SOFTDESK_HASH_API'
                LEFT JOIN LATERAL (
                    SELECT h.id, h.razao_social, h.nome_fantasia, h.codigo_integracao
                    FROM helpdesk_clientehelpdesk h
                    WHERE h.cliente_conversys_id = c.id
                       OR (c.codigo_integracao IS NOT NULL AND h.codigo_integracao::text = c.codigo_integracao::text)
                    ORDER BY CASE WHEN c.codigo_integracao IS NOT NULL AND h.codigo_integracao::text = c.codigo_integracao::text THEN 0 ELSE 1 END, h.id
                    LIMIT 1
                ) hp ON true
                ORDER BY c.nome
                LIMIT %s
                """,
                [limit],
            )
            out = []
            for cid, nome, codigo, hid, hcodigo, hnome, has_hash in cursor.fetchall():
                out.append(
                    {
                        "id": cid,
                        "nome": nome or "",
                        "codigo_integracao": codigo or "",
                        "helpdesk_id": hid,
                        "helpdesk_codigo_integracao": hcodigo or "",
                        "helpdesk_nome": hnome or "",
                        "has_hash": bool(has_hash),
                    }
                )
            return out
    except Exception:
        logger.exception("softdesk.client_options_failed")
        return []


@method_decorator(ensure_csrf_cookie, name="dispatch")
class IntegrationDashboardView(TemplateView):
    """Acompanhamento de logs e fila — acesso público (sem login)."""

    template_name = "monitoring/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        company = (self.request.GET.get("company_id") or "").strip()

        logs_qs = SapIntegrationLog.objects.all().order_by("-created_at")
        queue_qs = SapQueue.objects.all().order_by("-created_at")
        if company:
            logs_qs = logs_qs.filter(company_id=company)
            queue_qs = queue_qs.filter(company_id=company)

        ctx["company_filter"] = company
        ctx["logs"] = list(logs_qs[:100])
        ctx["queue"] = list(queue_qs[:100])
        since = timezone.now() - timedelta(hours=24)
        ctx["stats"] = {
            "queue_pending": SapQueue.objects.filter(status=SapQueue.Status.PENDING).count(),
            "queue_error": SapQueue.objects.filter(status=SapQueue.Status.ERROR).count(),
            "logs_error_24h": SapIntegrationLog.objects.filter(
                status=SapIntegrationLog.Status.ERROR,
                created_at__gte=since,
            ).count(),
        }
        if company and "conversys" in settings.DATABASES:
            ctx["departments_count"] = DepartamentoSap.objects.filter(company_id=company).count()
            ctx["users_sap_count"] = UsuarioSap.objects.filter(company_id=company).count()
        else:
            ctx["departments_count"] = None
            ctx["users_sap_count"] = None

        if company:
            pi_qs = PurchaseInvoiceImport.objects.filter(company_id=company).order_by("-synced_at", "-doc_entry")
            ctx["purchase_imports_count"] = pi_qs.count()
            paginator = Paginator(pi_qs, PURCHASE_IMPORTS_PER_PAGE)
            raw_page = (self.request.GET.get("pi_page") or "1").strip()
            try:
                page_num = max(1, int(raw_page))
            except ValueError:
                page_num = 1
            try:
                ctx["purchase_imports"] = paginator.page(page_num)
            except InvalidPage:
                ctx["purchase_imports"] = paginator.page(paginator.num_pages or 1)
        else:
            ctx["purchase_imports"] = None
            ctx["purchase_imports_count"] = None

        ctx["conversys_nf_entrada_enabled"] = conversys_nf_entrada_integration_ready()
        ctx["conversys_nf_entrada_env"] = conversys_nf_entrada_env_flags()
        return ctx


@method_decorator(csrf_protect, name="dispatch")
class IntegrationDepartmentsSyncView(View):
    """POST: GET ``Departments`` no Service Layer e persiste em ``departamentos_sap`` (historico_clientes)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        company = (request.POST.get("company_id") or "").strip()
        if not company:
            messages.error(request, "Informe o company_id (mesmo do JWT / credencial SAP).")
            return redirect(reverse("integration-dashboard"))

        try:
            result = sync_departments(company)
        except ValueError as exc:
            messages.error(request, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("departments_sync failed company_id=%s", company)
            messages.error(request, f"Falha na sincronização de departamentos: {exc}")
        else:
            msg = (
                f"Departamentos sincronizados para «{result['company_id']}»: "
                f"{result['inserted']} novo(s), {result['updated']} atualizado(s), "
                f"{result['skipped']} ignorado(s); {result['total_api']} registro(s) na API."
            )
            if result.get("errors_sample"):
                msg += f" Avisos: {result['errors_sample'][:3]}"
            messages.success(request, msg)

        return redirect(f"{reverse('integration-dashboard')}?company_id={company}")


@method_decorator(csrf_protect, name="dispatch")
class IntegrationUsersSyncView(View):
    """POST: GET ``Users`` no Service Layer e persiste JSON bruto em ``usuarios_sap``."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        company = (request.POST.get("company_id") or "").strip()
        if not company:
            messages.error(request, "Informe o company_id (mesmo do JWT / credencial SAP).")
            return redirect(reverse("integration-dashboard"))

        try:
            result = sync_users(company)
        except ValueError as exc:
            messages.error(request, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("users_sync failed company_id=%s", company)
            messages.error(request, f"Falha na sincronização de usuários SAP: {exc}")
        else:
            msg = (
                f"Usuários SAP sincronizados para «{result['company_id']}»: "
                f"{result['inserted']} novo(s), {result['updated']} atualizado(s), "
                f"{result['skipped']} ignorado(s); {result['total_api']} registro(s) na API."
            )
            if result.get("errors_sample"):
                msg += f" Avisos: {result['errors_sample'][:3]}"
            messages.success(request, msg)

        return redirect(f"{reverse('integration-dashboard')}?company_id={company}")


@method_decorator(csrf_protect, name="dispatch")
class IntegrationUsersConversysLinkView(View):
    """POST: ``usuarios_sap`` → tabela de usuários do Conversys (inclusão/alteração)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        company = (request.POST.get("company_id") or "").strip()
        if not company:
            messages.error(request, "Informe o company_id.")
            return redirect(reverse("integration-dashboard"))

        try:
            result = sync_usuario_sap_to_conversys_users(company)
        except ValueError as exc:
            messages.error(request, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("users_conversys_sync failed company_id=%s", company)
            messages.error(request, f"Falha ao propagar usuários para o Conversys: {exc}")
        else:
            link = result.get("userprofile_link", "")
            link_part = f" [{link}]" if link else ""
            msg = (
                f"«{result['user_table']}» + «{result['userprofile_table']}»{link_part}: "
                f"{result['inserted']} inclusão(ões), {result['updated']} alteração(ões), "
                f"{result['skipped']} ignorado(s)."
            )
            if result.get("errors_sample"):
                msg += f" Detalhes: {result['errors_sample'][:2]}"
            messages.success(request, msg)

        return redirect(f"{reverse('integration-dashboard')}?company_id={company}")


@method_decorator(csrf_protect, name="dispatch")
class IntegrationSoftdeskUsersLinkView(View):
    """POST: API de usuários Softdesk → ``userprofiles.codigo_usuario_softdesk`` (Conversys)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        company = (request.POST.get("company_id") or "").strip()
        if not company:
            messages.error(request, "Informe o company_id.")
            return redirect(reverse("integration-dashboard"))

        try:
            result = sync_softdesk_users_to_userprofile(company_id=company)
        except ValueError as exc:
            messages.error(request, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("softdesk_users_sync failed company_id=%s", company)
            messages.error(request, f"Falha ao vincular usuários Softdesk no UserProfile: {exc}")
        else:
            msg = (
                f"UserProfile Softdesk ID: {result['updated']} atualizado(s), "
                f"{result['unchanged']} sem mudança, {result['not_found']} sem correspondência, "
                f"{result['skipped']} ignorado(s); API retornou {result['total_api']} registro(s)."
            )
            if result.get("errors_sample"):
                msg += f" Detalhes: {result['errors_sample'][:2]}"
            messages.success(request, msg)

        return redirect(f"{reverse('integration-dashboard')}?company_id={company}")


@method_decorator(csrf_protect, name="dispatch")
class SoftdeskUsersValidationView(TemplateView):
    """Página dedicada para consumir a API de usuários e exibir o JSON bruto."""

    template_name = "monitoring/softdesk_users_validation.html"
    api_url = "https://conversys.soft4.com.br/api/api.php/usuario/"

    def _render(
        self,
        request: HttpRequest,
        *,
        json_output: str,
        error_detail: str = "",
        cliente_codigo: str = "",
        integration_output: str = "",
        email_user_rows: list | None = None,
        email_user_lookup_error: str = "",
        email_users_table_qualified: str = "",
        extracted_emails: list | None = None,
        softdesk_usuario_import_stats: dict | None = None,
        softdesk_import_preview: dict[str, object] | None = None,
        import_profile_sync_output: str = "",
    ) -> HttpResponse:
        if email_user_rows is None:
            email_user_rows = []
        if extracted_emails is None:
            extracted_emails = []
        profile_frame = fetch_user_profiles_table_preview()
        ctx: dict = {
            "api_url": self.api_url,
            "json_output": json_output,
            "error_detail": error_detail,
            "cliente_codigo": cliente_codigo,
            "integration_output": integration_output,
            "email_user_rows": email_user_rows,
            "email_user_lookup_error": email_user_lookup_error,
            "email_users_table_qualified": email_users_table_qualified,
            "extracted_emails": extracted_emails,
            "softdesk_import_columns": [],
            "softdesk_import_rows": [],
            "softdesk_import_total": 0,
            "softdesk_import_limit": 0,
            "softdesk_import_error": "",
            "import_email_user_rows": [],
            "import_email_user_lookup_error": "",
            "import_email_users_table_qualified": "",
            "import_profile_sync_output": import_profile_sync_output,
            "softdesk_client_options": _softdesk_client_options(),
            **profile_frame,
        }
        if softdesk_usuario_import_stats is not None:
            ctx["softdesk_usuario_import_stats"] = softdesk_usuario_import_stats
        if softdesk_import_preview:
            ctx.update(softdesk_import_preview)
        ck = (cliente_codigo or "").strip()
        if ck:
            imp_em = match_softdesk_import_emails_to_conversys_users(ck)
            ctx["import_email_user_rows"] = imp_em["import_email_user_rows"]
            ctx["import_email_user_lookup_error"] = imp_em["import_email_user_lookup_error"]
            ctx["import_email_users_table_qualified"] = imp_em["import_email_users_table_qualified"]
        return render(request, self.template_name, ctx)

    def get(self, request: HttpRequest) -> HttpResponse:
        cliente_codigo = softdesk_cliente_codigo((request.GET.get("cliente") or "").strip())
        return self._render(
            request,
            json_output="",
            cliente_codigo=cliente_codigo,
        )

    def post(self, request: HttpRequest) -> HttpResponse:
        client = SoftdeskAPIClient()
        cliente_codigo = softdesk_cliente_codigo((request.POST.get("cliente_codigo") or "").strip())
        action = (request.POST.get("action") or "fetch_json").strip()
        if not cliente_codigo:
            return self._render(
                request,
                json_output="",
                error_detail="Informe o código do cliente (parâmetro cliente).",
                cliente_codigo=cliente_codigo,
            )

        if action == "integrate_conversys":
            try:
                result = sync_softdesk_users_to_userprofile_by_email(
                    softdesk_client_code=cliente_codigo,
                )
                integration_output = json.dumps(result, ensure_ascii=False, indent=2)
                return self._render(
                    request,
                    json_output="",
                    cliente_codigo=cliente_codigo,
                    integration_output=integration_output,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("softdesk_users_validation.integrate_conversys_failed")
                return self._render(
                    request,
                    json_output="",
                    error_detail=str(exc),
                    cliente_codigo=cliente_codigo,
                )

        if action == "sync_import_to_userprofile":
            try:
                result = sync_softdesk_import_to_userprofile_via_email_assoc(
                    softdesk_client_code=cliente_codigo,
                )
                sync_json = json.dumps(result, ensure_ascii=False, indent=2)
                return self._render(
                    request,
                    json_output="",
                    cliente_codigo=cliente_codigo,
                    import_profile_sync_output=sync_json,
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception("softdesk_users_validation.sync_import_to_userprofile_failed")
                return self._render(
                    request,
                    json_output="",
                    error_detail=str(exc),
                    cliente_codigo=cliente_codigo,
                )

        try:
            data = client.request_json("GET", "api/api.php/usuario/", params={"cliente": cliente_codigo})
            json_output = json.dumps(data, ensure_ascii=False, indent=2)
            import_stats = persist_softdesk_usuario_api_payload(cliente_codigo, data)
            import_preview = fetch_softdesk_usuario_import_preview(cliente_codigo)
            email_lookup = match_softdesk_payload_emails_to_conversys_users(data)
            return self._render(
                request,
                json_output=json_output,
                cliente_codigo=cliente_codigo,
                email_user_rows=email_lookup["email_user_rows"],
                email_user_lookup_error=email_lookup["email_user_lookup_error"],
                email_users_table_qualified=email_lookup["users_table_qualified"],
                extracted_emails=email_lookup["extracted_emails"],
                softdesk_usuario_import_stats=import_stats,
                softdesk_import_preview=import_preview,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("softdesk_users_validation.fetch_failed")
            return self._render(
                request,
                json_output="",
                error_detail=str(exc),
                cliente_codigo=cliente_codigo,
            )


@method_decorator(csrf_protect, name="dispatch")
class IntegrationPurchaseInvoicesSyncView(View):
    """POST: GET ``PurchaseInvoices`` no Service Layer, grava JSON em MEDIA_ROOT e metadados no default DB."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        company = (request.POST.get("company_id") or "").strip()
        if not company:
            messages.error(request, "Informe o company_id (mesmo do JWT / credencial SAP).")
            return redirect(reverse("integration-dashboard"))

        raw_max = (request.POST.get("max_records") or "100").strip()
        try:
            max_records = max(1, min(int(raw_max), 2000))
        except ValueError:
            max_records = 100

        try:
            result = sync_purchase_invoices(company, max_records=max_records)
        except ValueError as exc:
            messages.error(request, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("purchase_invoices_sync failed company_id=%s", company)
            messages.error(request, f"Falha na importação de notas de compra: {exc}")
        else:
            msg = (
                f"Purchase Invoices importados para «{result['company_id']}»: "
                f"{result['inserted']} novo(s), {result['updated']} atualizado(s), "
                f"{result['skipped']} ignorado(s); {result['fetched']} registro(s) obtidos na API."
            )
            if result.get("errors_sample"):
                msg += f" Avisos: {result['errors_sample'][:3]}"
            messages.success(request, msg)

        return redirect(f"{reverse('integration-dashboard')}?company_id={company}")


@method_decorator(csrf_protect, name="dispatch")
class IntegratePurchaseInvoiceConversysView(View):
    """POST: envia uma NF de entrada importada para a API do backend Conversys (ambiente-conversys)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        company = (request.POST.get("company_id") or "").strip()
        if not company:
            messages.error(request, "company_id é obrigatório.")
            return redirect(reverse("integration-dashboard"))

        row = get_object_or_404(PurchaseInvoiceImport, pk=pk, company_id=company)
        result = push_purchase_invoice_nf_entrada(row, client_company_id=company)
        if result["ok"]:
            PurchaseInvoiceImport.objects.filter(pk=row.pk).update(conversys_synced_at=timezone.now())
            messages.success(request, result["detail"])
        else:
            messages.error(request, result["detail"])

        params: dict[str, str] = {"company_id": company}
        pi_page = (request.POST.get("pi_page") or "").strip()
        if pi_page.isdigit() and int(pi_page) > 0:
            params["pi_page"] = str(int(pi_page))
        return redirect(f"{reverse('integration-dashboard')}?{urlencode(params)}")


class PurchaseInvoiceJsonView(View):
    """GET: corpo JSON salvo na importação (exige ``company_id`` na query, igual ao painel)."""

    http_method_names = ["get"]

    def get(self, request: HttpRequest, pk: int) -> HttpResponse:
        company = (request.GET.get("company_id") or "").strip()
        if not company:
            return HttpResponse(
                "Parâmetro company_id é obrigatório.",
                status=400,
                content_type="text/plain; charset=utf-8",
            )
        row = get_object_or_404(PurchaseInvoiceImport, pk=pk, company_id=company)
        path = row.absolute_json_path()
        if not path.is_file():
            return HttpResponse(
                "Arquivo JSON não encontrado no disco.",
                status=404,
                content_type="text/plain; charset=utf-8",
            )
        body = path.read_bytes()
        return HttpResponse(body, content_type="application/json; charset=utf-8")


@method_decorator(ensure_csrf_cookie, name="dispatch")
class SoftdeskSyncDashboardView(TemplateView):
    """Chamados com código helpdesk + abertos; botão chama API RetornaDossie."""

    template_name = "monitoring/softdesk_sync.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        rows, err = load_sync_table_chamados()
        ctx["chamados"] = rows
        ctx["load_error"] = err
        ctx["softdesk_company_id"] = (self.request.GET.get("company_id") or "").strip()
        ctx["softdesk_selected_cliente_id"] = (
            self.request.GET.get("cliente_id") or getattr(settings, "SOFTDESK_DEFAULT_CLIENTE_ID", "")
        ).strip()
        ctx["softdesk_client_options"] = _softdesk_client_options()
        ctx["softdesk_auto_interval_sec"] = max(
            15, int(getattr(settings, "SOFTDESK_SYNC_UI_AUTO_INTERVAL_SECONDS", "60"))
        )
        ctx["softdesk_auto_first_delay_sec"] = max(
            0, int(getattr(settings, "SOFTDESK_SYNC_UI_AUTO_FIRST_DELAY_SECONDS", "3"))
        )
        ctx["softdesk_auto_enabled"] = bool(getattr(settings, "SOFTDESK_SYNC_UI_AUTO_ENABLED", False))
        return ctx


def _chamados_json_payload() -> dict[str, object]:
    rows, err = load_sync_table_chamados()
    return {"ok": True, "chamados": rows, "load_error": err}


def _request_json_payload(request: HttpRequest) -> dict[str, object]:
    raw = (request.body or b"").strip()
    if not raw:
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _resolve_cliente_helpdesk_id_from_cliente(
    cliente_id: int | None,
    *,
    explicit_cliente_helpdesk_id: int | None = None,
) -> tuple[int | None, dict[str, object] | None, str | None]:
    """
    O painel recebe ``clientes_cliente.id``. O dossiê grava em ``helpdesk_chamado.cliente_helpdesk_id``,
    então resolvemos o vínculo para ``helpdesk_clientehelpdesk.id``.
    """
    if explicit_cliente_helpdesk_id:
        return explicit_cliente_helpdesk_id, {"mode": "explicit_cliente_helpdesk_id"}, None
    if not cliente_id:
        return None, None, None
    tenant = resolve_softdesk_tenant(cliente_id)
    if not tenant:
        return None, None, f"clientes_cliente.id={cliente_id} não existe."
    meta = tenant.as_dict()
    if not tenant.cliente_helpdesk_id:
        return None, meta, f"Não há helpdesk_clientehelpdesk vinculado ao cliente Conversys {cliente_id}."
    return tenant.cliente_helpdesk_id, meta, None


class SoftdeskChamadosJsonView(View):
    """GET — apenas recarrega a tabela (PostgreSQL), sem chamar o dossiê Soft4."""

    http_method_names = ["get"]

    def get(self, request: HttpRequest) -> HttpResponse:
        return JsonResponse(_chamados_json_payload(), json_dumps_params={"ensure_ascii": False})


@method_decorator(csrf_protect, name="dispatch")
class SoftdeskSyncCycleView(View):
    """
    POST — para cada linha da tabela: RetornaDossie + ``sync_chamado_from_dossie``;
    devolve a tabela atualizada e um resumo do ciclo (CSRF obrigatório).
    """

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        batch_max = max(1, min(int(getattr(settings, "SOFTDESK_SYNC_UI_BATCH_MAX", "200")), 2000))
        delay_ms = max(0, int(getattr(settings, "SOFTDESK_SYNC_UI_INTER_DOSSIE_DELAY_MS", "0")))
        payload = _request_json_payload(request)
        company_id = (str(payload.get("company_id") or "").strip() or None)

        rows, load_err = load_sync_table_chamados()
        if load_err:
            return JsonResponse(
                {"ok": False, "chamados": [], "load_error": load_err, "sync_cycle": None},
                status=503,
                json_dumps_params={"ensure_ascii": False},
            )

        to_run = rows[:batch_max]
        results: list[dict[str, object]] = []
        ok_count = 0
        err_count = 0

        for row in to_run:
            codigo = str(row.get("codigo") or "").strip()
            if not codigo:
                continue
            try:
                data = fetch_dossie(codigo, cliente=company_id)
                sync_result = sync_chamado_from_dossie(codigo, data)
                ok = bool(sync_result.get("ok"))
                if ok:
                    ok_count += 1
                else:
                    err_count += 1
                results.append(
                    {
                        "codigo": codigo,
                        "ok": ok,
                        "detail": (sync_result.get("detail") or "")[:500],
                    }
                )
            except RuntimeError as exc:
                err_count += 1
                results.append({"codigo": codigo, "ok": False, "detail": str(exc)[:500]})
                logger.warning("softdesk.sync_cycle.dossie_failed", extra={"codigo": codigo, "error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                err_count += 1
                results.append({"codigo": codigo, "ok": False, "detail": str(exc)[:500]})
                logger.exception("softdesk.sync_cycle.row_failed", extra={"codigo": codigo})

            if delay_ms > 0:
                time.sleep(delay_ms / 1000.0)

        users_sync: dict[str, object]
        try:
            users_result = sync_softdesk_users_to_userprofile(company_id=company_id)
            users_sync = {
                "ok": True,
                "company_id": users_result.get("company_id") or (company_id or ""),
                "total_api": users_result.get("total_api", 0),
                "updated": users_result.get("updated", 0),
                "unchanged": users_result.get("unchanged", 0),
                "not_found": users_result.get("not_found", 0),
                "skipped": users_result.get("skipped", 0),
                "errors_sample": users_result.get("errors_sample", []),
            }
        except Exception as exc:  # noqa: BLE001
            logger.exception("softdesk.sync_cycle.users_sync_failed")
            users_sync = {
                "ok": False,
                "company_id": company_id or "",
                "detail": str(exc)[:500],
            }

        rows_after, err_after = load_sync_table_chamados()
        return JsonResponse(
            {
                "ok": True,
                "chamados": rows_after,
                "load_error": err_after,
                "sync_cycle": {
                    "batch_max": batch_max,
                    "linhas_na_lista": len(rows),
                    "processadas": len(results),
                    "ok_count": ok_count,
                    "error_count": err_count,
                    "users_sync": users_sync,
                    "finished_at": timezone.now().isoformat(),
                    "results": results,
                },
            },
            json_dumps_params={"ensure_ascii": False},
        )


@method_decorator(csrf_protect, name="dispatch")
class SoftdeskChamadosDossieListSyncView(View):
    """
    POST JSON: ``{"chamados": "40675, 40676"}`` ou lista; opcional ``cliente_id``
    — ``clientes_cliente.id`` resolvido para ``helpdesk_clientehelpdesk`` antes de gravar.
    """

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        payload = _request_json_payload(request)
        raw_field = payload.get("chamados")
        if raw_field is None:
            raw_field = payload.get("codigos")
        codigos, parse_stats = codigos_from_chamados_payload(raw_field)
        if not codigos:
            return JsonResponse(
                {
                    "detail": "Informe ao menos um código em chamados (texto separado por vírgula ou lista JSON).",
                    "parse": parse_stats,
                },
                status=400,
                json_dumps_params={"ensure_ascii": False},
            )
        cliente_id: int | None = None
        raw_cliente = payload.get("cliente_id")
        if raw_cliente is not None and str(raw_cliente).strip() != "":
            s = str(raw_cliente).strip()
            if not s.isdigit():
                return JsonResponse(
                    {
                        "detail": "cliente_id deve ser numérico (inteiro positivo) quando informado.",
                        "parse": parse_stats,
                    },
                    status=400,
                    json_dumps_params={"ensure_ascii": False},
                )
            cliente_id = int(s)
            if cliente_id <= 0:
                return JsonResponse(
                    {
                        "detail": "cliente_id deve ser um inteiro positivo.",
                        "parse": parse_stats,
                    },
                    status=400,
                    json_dumps_params={"ensure_ascii": False},
                )
        explicit_hid: int | None = None
        raw_ch = payload.get("cliente_helpdesk_id")
        if raw_ch is not None and str(raw_ch).strip() != "":
            s = str(raw_ch).strip()
            if s.isdigit() and int(s) > 0:
                explicit_hid = int(s)
        cliente_hid, cliente_meta, cliente_err = _resolve_cliente_helpdesk_id_from_cliente(
            cliente_id,
            explicit_cliente_helpdesk_id=explicit_hid,
        )
        if cliente_err:
            return JsonResponse(
                {"detail": cliente_err, "cliente": cliente_meta, "parse": parse_stats},
                status=400,
                json_dumps_params={"ensure_ascii": False},
            )
        delay_ms = max(0, int(getattr(settings, "SOFTDESK_SYNC_UI_INTER_DOSSIE_DELAY_MS", "0")))
        out = sync_chamados_por_lista_dossie(
            codigos,
            delay_ms=delay_ms,
            cliente_helpdesk_id=cliente_hid,
            cliente=cliente_id,
        )
        out["parse"] = parse_stats
        out["cliente"] = cliente_meta
        return JsonResponse(out, json_dumps_params={"ensure_ascii": False})


class SoftdeskDossieFetchView(View):
    """GET ?codigo= — proxy do dossiê; opcional ``cliente_id`` (Conversys) para gravar no chamado."""

    http_method_names = ["get"]

    def get(self, request: HttpRequest) -> HttpResponse:
        codigo = (request.GET.get("codigo") or "").strip()
        if not codigo:
            return JsonResponse({"detail": "Parâmetro codigo é obrigatório."}, status=400)
        cliente_raw = (request.GET.get("cliente_id") or "").strip()
        cliente_id = int(cliente_raw) if cliente_raw.isdigit() and int(cliente_raw) > 0 else None
        ch_raw = (request.GET.get("cliente_helpdesk_id") or "").strip()
        explicit_hid = int(ch_raw) if ch_raw.isdigit() and int(ch_raw) > 0 else None
        cliente_hid, cliente_meta, cliente_err = _resolve_cliente_helpdesk_id_from_cliente(
            cliente_id,
            explicit_cliente_helpdesk_id=explicit_hid,
        )
        if cliente_err:
            return JsonResponse({"detail": cliente_err, "cliente": cliente_meta}, status=400)
        try:
            data = fetch_dossie(codigo, cliente=cliente_id)
        except RuntimeError as exc:
            return JsonResponse({"detail": str(exc)}, status=502)
        if isinstance(data, dict):
            sync_result = sync_chamado_from_dossie(codigo, data, cliente_helpdesk_id=cliente_hid)
            data = {**data, "_conversys_sync": sync_result, "_cliente": cliente_meta}
        return JsonResponse(data, json_dumps_params={"ensure_ascii": False})


def _ultimos_monitor_context() -> dict[str, object]:
    cliente_codigo = int(getattr(settings, "SOFTDESK_ULTIMOS_CLIENTE_CODIGO", 152) or 152)
    chd_id = getattr(settings, "SOFTDESK_ULTIMOS_CLIENTE_HELPDESK_ID", None)
    runs = list(SoftdeskUltimosChamadosRun.objects.all()[:50])
    latest = runs[0] if runs else None
    running = SoftdeskUltimosChamadosRun.objects.filter(
        status=SoftdeskUltimosChamadosRun.Status.RUNNING
    ).exists()
    return {
        "enabled": getattr(settings, "SOFTDESK_ULTIMOS_CHAMADOS_ENABLED", True),
        "interval_sec": int(getattr(settings, "SOFTDESK_ULTIMOS_INTERVAL_SECONDS", 60)),
        "cliente_softdesk_codigo": cliente_codigo,
        "cliente_helpdesk_id": chd_id,
        "api_url": ultimos_api_url(cliente_codigo),
        "runs": runs,
        "latest_run": latest,
        "running": running,
        "celery_broker": (getattr(settings, "CELERY_BROKER_URL", "") or "")[:80],
    }


@method_decorator(ensure_csrf_cookie, name="dispatch")
class SoftdeskUltimosChamadosMonitorView(TemplateView):
    """Acompanhamento do ciclo ``RetornaUltimosChamadosCliente`` (Celery Beat + histórico)."""

    template_name = "monitoring/softdesk_ultimos_monitor.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(_ultimos_monitor_context())
        return ctx


class SoftdeskUltimosChamadosStatusJsonView(View):
    """GET — último ciclo e histórico (auto-refresh da página de acompanhamento)."""

    http_method_names = ["get"]

    def get(self, request: HttpRequest) -> HttpResponse:
        ctx = _ultimos_monitor_context()
        latest = ctx.get("latest_run")
        latest_payload = None
        if latest:
            latest_payload = {
                "id": latest.pk,
                "status": latest.status,
                "trigger": latest.trigger,
                "started_at": latest.started_at.isoformat() if latest.started_at else None,
                "finished_at": latest.finished_at.isoformat() if latest.finished_at else None,
                "itens_api": latest.itens_api,
                "chamados_unicos": latest.chamados_unicos,
                "ok_count": latest.ok_count,
                "error_count": latest.error_count,
                "api_error": (latest.api_error or "")[:500],
                "cliente_helpdesk_id": latest.cliente_helpdesk_id,
                "results": latest.results_list()[:30],
            }
        return JsonResponse(
            {
                "ok": True,
                "enabled": ctx["enabled"],
                "interval_sec": ctx["interval_sec"],
                "cliente_softdesk_codigo": ctx["cliente_softdesk_codigo"],
                "cliente_helpdesk_id": ctx["cliente_helpdesk_id"],
                "api_url": ctx["api_url"],
                "running": ctx["running"],
                "latest": latest_payload,
            },
            json_dumps_params={"ensure_ascii": False},
        )


@method_decorator(csrf_protect, name="dispatch")
class SoftdeskUltimosChamadosRunNowView(View):
    """POST — dispara um ciclo imediato (mesmo fluxo do Beat)."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest) -> HttpResponse:
        payload = _request_json_payload(request)
        cliente_codigo = payload.get("cliente_codigo") or payload.get("cliente")
        cod: int | None = None
        if cliente_codigo is not None and str(cliente_codigo).strip().isdigit():
            cod = int(str(cliente_codigo).strip())
        chd_raw = payload.get("cliente_helpdesk_id")
        chd: int | None = None
        if chd_raw is not None and str(chd_raw).strip().isdigit():
            v = int(str(chd_raw).strip())
            if v > 0:
                chd = v
        out = run_ultimos_chamados_sync(
            cliente_codigo=cod,
            cliente_helpdesk_id=chd,
            trigger="api",
        )
        status = 200 if out.get("ok") else (409 if out.get("skipped") else 502)
        return JsonResponse(out, status=status, json_dumps_params={"ensure_ascii": False})
