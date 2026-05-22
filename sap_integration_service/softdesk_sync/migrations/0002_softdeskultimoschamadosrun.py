# Generated for RetornaUltimosChamadosCliente periodic sync

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("softdesk_sync", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="SoftdeskUltimosChamadosRun",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("trigger", models.CharField(default="celery", max_length=32)),
                ("cliente_softdesk_codigo", models.PositiveIntegerField(db_index=True)),
                ("cliente_helpdesk_id", models.PositiveIntegerField(blank=True, null=True)),
                ("cliente_helpdesk_origem", models.CharField(blank=True, default="", max_length=32)),
                ("api_url", models.CharField(blank=True, default="", max_length=512)),
                ("itens_api", models.PositiveIntegerField(default=0)),
                ("chamados_unicos", models.PositiveIntegerField(default=0)),
                ("ok_count", models.PositiveIntegerField(default=0)),
                ("error_count", models.PositiveIntegerField(default=0)),
                ("api_error", models.TextField(blank=True, default="")),
                ("results_json", models.TextField(blank=True, default="")),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("running", "Em execução"),
                            ("success", "Sucesso"),
                            ("partial", "Parcial"),
                            ("error", "Erro"),
                        ],
                        db_index=True,
                        default="running",
                        max_length=16,
                    ),
                ),
                ("started_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "Ciclo últimos chamados Softdesk",
                "verbose_name_plural": "Ciclos últimos chamados Softdesk",
                "ordering": ("-started_at",),
            },
        ),
    ]
