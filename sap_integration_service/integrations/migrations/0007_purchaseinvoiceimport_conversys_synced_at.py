from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("integrations", "0006_rename_xml_path_to_json"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseinvoiceimport",
            name="conversys_synced_at",
            field=models.DateTimeField(
                blank=True,
                db_index=True,
                help_text="Último envio bem-sucedido para a API do Conversys (NF entrada).",
                null=True,
            ),
        ),
    ]
