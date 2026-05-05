# Generated manually for PurchaseInvoiceImport.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("integrations", "0004_remove_departamentosap_legacy"),
    ]

    operations = [
        migrations.CreateModel(
            name="PurchaseInvoiceImport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("company_id", models.CharField(db_index=True, max_length=64)),
                ("doc_entry", models.IntegerField(help_text="Chave interna B1 (DocEntry).")),
                ("doc_num", models.IntegerField(blank=True, help_text="Número do documento (DocNum).", null=True)),
                (
                    "card_code",
                    models.CharField(
                        blank=True,
                        help_text="Código do PN fornecedor (CardCode).",
                        max_length=64,
                    ),
                ),
                ("doc_date", models.DateField(blank=True, null=True)),
                ("doc_total", models.DecimalField(blank=True, decimal_places=6, max_digits=19, null=True)),
                (
                    "xml_relative_path",
                    models.CharField(
                        help_text="Caminho relativo a MEDIA_ROOT (ex.: sap_purchase_invoices/tenant/123.xml).",
                        max_length=512,
                    ),
                ),
                ("synced_at", models.DateTimeField(blank=True, db_index=True, null=True)),
            ],
            options={
                "verbose_name": "Importação Purchase Invoice (SAP)",
                "verbose_name_plural": "Importações Purchase Invoices (SAP)",
                "db_table": "purchase_invoice_imports",
                "ordering": ("-synced_at", "-doc_entry"),
            },
        ),
        migrations.AddConstraint(
            model_name="purchaseinvoiceimport",
            constraint=models.UniqueConstraint(
                fields=("company_id", "doc_entry"),
                name="uniq_purchase_invoice_import_company_docentry",
            ),
        ),
    ]
