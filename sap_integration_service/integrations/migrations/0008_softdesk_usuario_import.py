from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("integrations", "0007_purchaseinvoiceimport_conversys_synced_at"),
    ]

    operations = [
        migrations.CreateModel(
            name="SoftdeskUsuarioImport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "softdesk_cliente_codigo",
                    models.CharField(
                        db_index=True,
                        help_text="Código do cliente no Softdesk (parâmetro cliente na API).",
                        max_length=32,
                    ),
                ),
                (
                    "codigo",
                    models.BigIntegerField(
                        db_index=True,
                        help_text="Identificador do usuário na Softdesk (campo codigo no JSON).",
                    ),
                ),
                ("nome", models.CharField(blank=True, max_length=512)),
                ("login", models.CharField(blank=True, max_length=256)),
                (
                    "data_expiracao",
                    models.CharField(
                        blank=True,
                        help_text="Valor bruto retornado pela API (ex.: string vazia ou data).",
                        max_length=128,
                    ),
                ),
                ("status", models.IntegerField(blank=True, null=True)),
                ("email", models.CharField(blank=True, db_index=True, max_length=320)),
                (
                    "payload_json",
                    models.JSONField(
                        blank=True,
                        help_text="Objeto completo do usuário na resposta da API (nested cliente, filial, etc.).",
                        null=True,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "Usuário Softdesk (importação)",
                "verbose_name_plural": "Usuários Softdesk (importações)",
                "db_table": "softdesk_usuario_imports",
                "ordering": ("softdesk_cliente_codigo", "codigo"),
            },
        ),
        migrations.AddConstraint(
            model_name="softdeskusuarioimport",
            constraint=models.UniqueConstraint(
                fields=("softdesk_cliente_codigo", "codigo"),
                name="uniq_softdesk_usuario_import_cliente_codigo",
            ),
        ),
    ]
