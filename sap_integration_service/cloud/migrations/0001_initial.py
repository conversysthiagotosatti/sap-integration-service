# Cloud: hipervisores e servidores físicos

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="Hipervisor",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nome", models.CharField(max_length=120, unique=True)),
                ("fabricante", models.CharField(blank=True, default="", help_text="Ex.: VMware, Microsoft, KVM/Proxmox.", max_length=80)),
                ("versao", models.CharField(blank=True, default="", max_length=64)),
                ("observacao", models.TextField(blank=True, default="")),
                ("ativo", models.BooleanField(default=True)),
                ("criado_em", models.DateTimeField(auto_now_add=True)),
                ("atualizado_em", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "Hipervisor",
                "verbose_name_plural": "Hipervisores",
                "ordering": ("nome",),
            },
        ),
        migrations.CreateModel(
            name="ServidorFisico",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nome", models.CharField(help_text="Identificação do servidor (hostname, rack, etc.).", max_length=120, unique=True)),
                ("cpus_fisicas", models.PositiveIntegerField(verbose_name="CPUs físicas")),
                ("cpus_virtuais", models.PositiveIntegerField(help_text="Capacidade de vCPUs ofertadas (informativo; não limita o hipervisor).", verbose_name="CPUs virtuais")),
                ("memoria_ram_gb", models.PositiveIntegerField(verbose_name="Memória RAM (GB)")),
                ("armazenamento_disco_gb", models.PositiveIntegerField(verbose_name="Armazenamento em disco (GB)")),
                ("gpus", models.PositiveSmallIntegerField(default=0, verbose_name="GPUs")),
                ("hipervisor_cpus", models.PositiveIntegerField(default=0, help_text="No máximo 20% das CPUs físicas.", verbose_name="CPUs do hipervisor")),
                ("hipervisor_memoria_gb", models.PositiveIntegerField(default=0, help_text="No máximo 20% da RAM física.", verbose_name="Memória do hipervisor (GB)")),
                ("hipervisor_armazenamento_gb", models.PositiveIntegerField(default=0, help_text="No máximo 20% do disco físico.", verbose_name="Armazenamento do hipervisor (GB)")),
                ("observacao", models.TextField(blank=True, default="")),
                ("ativo", models.BooleanField(default=True)),
                ("criado_em", models.DateTimeField(auto_now_add=True)),
                ("atualizado_em", models.DateTimeField(auto_now=True)),
                (
                    "hipervisor",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="servidores_fisicos",
                        to="cloud.hipervisor",
                        verbose_name="Hipervisor utilizado",
                    ),
                ),
            ],
            options={
                "verbose_name": "Servidor físico",
                "verbose_name_plural": "Servidores físicos",
                "ordering": ("nome",),
            },
        ),
    ]
