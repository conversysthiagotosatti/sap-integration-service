# Rename purchase invoice stored file path column (XML → JSON on disk).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("integrations", "0005_purchase_invoice_import"),
    ]

    operations = [
        migrations.RenameField(
            model_name="purchaseinvoiceimport",
            old_name="xml_relative_path",
            new_name="json_relative_path",
        ),
        migrations.AlterField(
            model_name="purchaseinvoiceimport",
            name="json_relative_path",
            field=models.CharField(
                max_length=512,
                help_text="Caminho relativo a MEDIA_ROOT (ex.: sap_purchase_invoices/tenant/123.json).",
            ),
        ),
    ]
