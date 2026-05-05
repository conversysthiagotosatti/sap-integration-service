from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.db import models


class SapClientCredential(models.Model):
    """
    Credenciais do SAP Service Layer por cliente (tenant).
    - client_code: identificador do cliente no seu cadastro (único).
    - company_id: deve coincidir com o claim company_id do JWT (único).
    """

    client_code = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="Código interno do cliente (ex.: código no ERP principal).",
    )
    client_name = models.CharField(
        max_length=256,
        blank=True,
        help_text="Nome legível do cliente (opcional).",
    )
    company_id = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="Identificador enviado no JWT (claim company_id) para localizar estas credenciais.",
    )
    base_url = models.URLField(max_length=512)
    company_db = models.CharField(max_length=128)
    username = models.CharField(max_length=128)
    password_encrypted = models.TextField(help_text="Senha do Service Layer criptografada (Fernet).")
    active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "sap_client_credentials"
        verbose_name = "Credencial SAP por cliente"
        verbose_name_plural = "Credenciais SAP por cliente"
        ordering = ("client_code",)

    def __str__(self) -> str:
        return f"{self.client_code} → SAP ({self.company_id})"


class PurchaseInvoiceImport(models.Model):
    """
    Metadados de nota de compra importada do SAP B1 (GET ``PurchaseInvoices``).
    O payload OData é persistido como arquivo JSON em ``MEDIA_ROOT`` (ver ``json_relative_path``).
    """

    company_id = models.CharField(max_length=64, db_index=True)
    doc_entry = models.IntegerField(help_text="Chave interna B1 (DocEntry).")
    doc_num = models.IntegerField(null=True, blank=True, help_text="Número do documento (DocNum).")
    card_code = models.CharField(max_length=64, blank=True, help_text="Código do PN fornecedor (CardCode).")
    doc_date = models.DateField(null=True, blank=True)
    doc_total = models.DecimalField(max_digits=19, decimal_places=6, null=True, blank=True)
    json_relative_path = models.CharField(
        max_length=512,
        help_text="Caminho relativo a MEDIA_ROOT (ex.: sap_purchase_invoices/tenant/123.json).",
    )
    synced_at = models.DateTimeField(null=True, blank=True, db_index=True)
    conversys_synced_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Último envio bem-sucedido para a API do Conversys (NF entrada).",
    )

    class Meta:
        db_table = "purchase_invoice_imports"
        verbose_name = "Importação Purchase Invoice (SAP)"
        verbose_name_plural = "Importações Purchase Invoices (SAP)"
        ordering = ("-synced_at", "-doc_entry")
        constraints = [
            models.UniqueConstraint(
                fields=("company_id", "doc_entry"),
                name="uniq_purchase_invoice_import_company_docentry",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.company_id} PI DocEntry={self.doc_entry}"

    def absolute_json_path(self) -> Path:
        return Path(settings.MEDIA_ROOT) / self.json_relative_path
