from django.contrib import admin

from cloud.models import Hipervisor, ServidorFisico


@admin.register(Hipervisor)
class HipervisorAdmin(admin.ModelAdmin):
    list_display = ("nome", "fabricante", "versao", "ativo", "atualizado_em")
    list_filter = ("ativo", "fabricante")
    search_fields = ("nome", "fabricante", "versao")
    readonly_fields = ("criado_em", "atualizado_em")


@admin.register(ServidorFisico)
class ServidorFisicoAdmin(admin.ModelAdmin):
    list_display = (
        "nome",
        "cpus_fisicas",
        "cpus_virtuais",
        "memoria_ram_gb",
        "armazenamento_disco_gb",
        "gpus",
        "hipervisor",
        "hipervisor_cpus",
        "hipervisor_memoria_gb",
        "hipervisor_armazenamento_gb",
        "ativo",
    )
    list_filter = ("ativo", "hipervisor")
    search_fields = ("nome", "hipervisor__nome")
    autocomplete_fields = ("hipervisor",)
    readonly_fields = ("criado_em", "atualizado_em", "limites_hipervisor_display")
    fieldsets = (
        (
            "Identificação",
            {"fields": ("nome", "ativo", "observacao")},
        ),
        (
            "Capacidade física",
            {
                "fields": (
                    "cpus_fisicas",
                    "cpus_virtuais",
                    "memoria_ram_gb",
                    "armazenamento_disco_gb",
                    "gpus",
                )
            },
        ),
        (
            "Hipervisor (máx. 20% da capacidade física)",
            {
                "fields": (
                    "hipervisor",
                    "limites_hipervisor_display",
                    "hipervisor_cpus",
                    "hipervisor_memoria_gb",
                    "hipervisor_armazenamento_gb",
                )
            },
        ),
        ("Auditoria", {"fields": ("criado_em", "atualizado_em")}),
    )

    @admin.display(description="Limites máx. hipervisor (20%)")
    def limites_hipervisor_display(self, obj: ServidorFisico | None) -> str:
        if not obj:
            return "—"
        lim = obj.limites_hipervisor()
        return (
            f"CPUs: {lim['cpus']} | "
            f"Memória: {lim['memoria_gb']} GB | "
            f"Disco: {lim['armazenamento_gb']} GB"
        )
