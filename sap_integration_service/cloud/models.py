from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models

HIPERVISOR_MAX_PERCENT = 20


def _limite_hipervisor(capacidade: int) -> int:
    """Máximo alocável ao hipervisor (20% da capacidade física informada)."""
    if capacidade <= 0:
        return 0
    return capacidade * HIPERVISOR_MAX_PERCENT // 100


class Hipervisor(models.Model):
    """Cadastro de hipervisores (VMware, Hyper-V, Proxmox, etc.)."""

    nome = models.CharField(max_length=120, unique=True)
    fabricante = models.CharField(
        max_length=80,
        blank=True,
        default="",
        help_text="Ex.: VMware, Microsoft, KVM/Proxmox.",
    )
    versao = models.CharField(max_length=64, blank=True, default="")
    observacao = models.TextField(blank=True, default="")
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Hipervisor"
        verbose_name_plural = "Hipervisores"
        ordering = ("nome",)

    def __str__(self) -> str:
        if self.fabricante:
            return f"{self.nome} ({self.fabricante})"
        return self.nome


class ServidorFisico(models.Model):
    """Servidor físico e fatia reservada ao hipervisor (até 20% de cada recurso físico)."""

    nome = models.CharField(max_length=120, unique=True, help_text="Identificação do servidor (hostname, rack, etc.).")
    cpus_fisicas = models.PositiveIntegerField(verbose_name="CPUs físicas")
    cpus_virtuais = models.PositiveIntegerField(
        verbose_name="CPUs virtuais",
        help_text="Capacidade de vCPUs ofertadas (informativo; não limita o hipervisor).",
    )
    memoria_ram_gb = models.PositiveIntegerField(verbose_name="Memória RAM (GB)")
    armazenamento_disco_gb = models.PositiveIntegerField(verbose_name="Armazenamento em disco (GB)")
    gpus = models.PositiveSmallIntegerField(default=0, verbose_name="GPUs")

    hipervisor = models.ForeignKey(
        Hipervisor,
        on_delete=models.PROTECT,
        related_name="servidores_fisicos",
        null=True,
        blank=True,
        verbose_name="Hipervisor utilizado",
    )
    hipervisor_cpus = models.PositiveIntegerField(
        default=0,
        verbose_name="CPUs do hipervisor",
        help_text=f"No máximo {HIPERVISOR_MAX_PERCENT}% das CPUs físicas.",
    )
    hipervisor_memoria_gb = models.PositiveIntegerField(
        default=0,
        verbose_name="Memória do hipervisor (GB)",
        help_text=f"No máximo {HIPERVISOR_MAX_PERCENT}% da RAM física.",
    )
    hipervisor_armazenamento_gb = models.PositiveIntegerField(
        default=0,
        verbose_name="Armazenamento do hipervisor (GB)",
        help_text=f"No máximo {HIPERVISOR_MAX_PERCENT}% do disco físico.",
    )

    observacao = models.TextField(blank=True, default="")
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Servidor físico"
        verbose_name_plural = "Servidores físicos"
        ordering = ("nome",)

    def __str__(self) -> str:
        return self.nome

    def limites_hipervisor(self) -> dict[str, int]:
        return {
            "cpus": _limite_hipervisor(self.cpus_fisicas),
            "memoria_gb": _limite_hipervisor(self.memoria_ram_gb),
            "armazenamento_gb": _limite_hipervisor(self.armazenamento_disco_gb),
        }

    def clean(self) -> None:
        super().clean()
        erros: dict[str, str] = {}

        if self.hipervisor_id and (
            self.hipervisor_cpus > 0 or self.hipervisor_memoria_gb > 0 or self.hipervisor_armazenamento_gb > 0
        ):
            if not self.hipervisor_id:
                erros["hipervisor"] = "Informe o hipervisor quando houver recursos alocados a ele."
        elif (self.hipervisor_cpus or self.hipervisor_memoria_gb or self.hipervisor_armazenamento_gb) and not self.hipervisor_id:
            erros["hipervisor"] = "Selecione o hipervisor para alocar CPUs, memória ou disco."

        limites = self.limites_hipervisor()
        if self.hipervisor_cpus > limites["cpus"]:
            erros["hipervisor_cpus"] = (
                f"Máximo {limites['cpus']} CPU(s) para o hipervisor "
                f"({HIPERVISOR_MAX_PERCENT}% de {self.cpus_fisicas} físicas)."
            )
        if self.hipervisor_memoria_gb > limites["memoria_gb"]:
            erros["hipervisor_memoria_gb"] = (
                f"Máximo {limites['memoria_gb']} GB de memória para o hipervisor "
                f"({HIPERVISOR_MAX_PERCENT}% de {self.memoria_ram_gb} GB físicos)."
            )
        if self.hipervisor_armazenamento_gb > limites["armazenamento_gb"]:
            erros["hipervisor_armazenamento_gb"] = (
                f"Máximo {limites['armazenamento_gb']} GB de disco para o hipervisor "
                f"({HIPERVISOR_MAX_PERCENT}% de {self.armazenamento_disco_gb} GB físicos)."
            )

        if erros:
            raise ValidationError(erros)

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
