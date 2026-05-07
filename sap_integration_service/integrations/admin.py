from django.contrib import admin

from integrations.forms import SapClientCredentialAdminForm
from integrations.models import PurchaseInvoiceImport, SapClientCredential, SoftdeskUsuarioImport


@admin.register(SapClientCredential)
class SapClientCredentialAdmin(admin.ModelAdmin):
    form = SapClientCredentialAdminForm
    list_display = (
        "client_code",
        "client_name",
        "company_id",
        "base_url",
        "company_db",
        "username",
        "active",
        "updated_at",
    )
    list_filter = ("active",)
    search_fields = ("client_code", "client_name", "company_id", "company_db", "username")
    readonly_fields = ("created_at", "updated_at", "password_masked")
    fieldsets = (
        (
            "Cliente",
            {
                "fields": (
                    "client_code",
                    "client_name",
                    "company_id",
                )
            },
        ),
        (
            "SAP Service Layer",
            {
                "fields": (
                    "base_url",
                    "company_db",
                    "username",
                    "sap_password",
                    "password_masked",
                    "active",
                )
            },
        ),
        ("Auditoria", {"fields": ("created_at", "updated_at")}),
    )

    @admin.display(description="Senha armazenada")
    def password_masked(self, obj: SapClientCredential | None) -> str:
        if not obj or not obj.pk or not (obj.password_encrypted or "").strip():
            return "—"
        return "•••••••• (criptografada)"


@admin.register(SoftdeskUsuarioImport)
class SoftdeskUsuarioImportAdmin(admin.ModelAdmin):
    list_display = (
        "softdesk_cliente_codigo",
        "codigo",
        "nome",
        "login",
        "email",
        "status",
        "updated_at",
    )
    list_filter = ("softdesk_cliente_codigo", "status")
    search_fields = ("nome", "login", "email", "codigo", "softdesk_cliente_codigo")
    readonly_fields = ("created_at", "updated_at")


@admin.register(PurchaseInvoiceImport)
class PurchaseInvoiceImportAdmin(admin.ModelAdmin):
    list_display = (
        "company_id",
        "doc_entry",
        "doc_num",
        "card_code",
        "doc_date",
        "doc_total",
        "synced_at",
        "conversys_synced_at",
    )
    list_filter = ("company_id",)
    search_fields = ("company_id", "card_code", "json_relative_path")
    readonly_fields = ("json_relative_path", "synced_at", "conversys_synced_at")
