from django.urls import path

from monitoring import process_views, views

urlpatterns = [
    path("", views.IntegrationDashboardView.as_view(), name="integration-dashboard"),
    path(
        "sync-departments/",
        views.IntegrationDepartmentsSyncView.as_view(),
        name="integration-sync-departments",
    ),
    path(
        "sync-users/",
        views.IntegrationUsersSyncView.as_view(),
        name="integration-sync-users",
    ),
    path(
        "sync-users-conversys/",
        views.IntegrationUsersConversysLinkView.as_view(),
        name="integration-sync-users-conversys",
    ),
    path(
        "sync-softdesk-users-userprofile/",
        views.IntegrationSoftdeskUsersLinkView.as_view(),
        name="integration-sync-softdesk-users-userprofile",
    ),
    path(
        "sync-purchase-invoices/",
        views.IntegrationPurchaseInvoicesSyncView.as_view(),
        name="integration-sync-purchase-invoices",
    ),
    path(
        "purchase-invoices/json/<int:pk>/",
        views.PurchaseInvoiceJsonView.as_view(),
        name="integration-purchase-invoice-json",
    ),
    path(
        "purchase-invoices/integrate-conversys/<int:pk>/",
        views.IntegratePurchaseInvoiceConversysView.as_view(),
        name="integration-purchase-invoice-conversys",
    ),
    path("softdesk/", views.SoftdeskSyncDashboardView.as_view(), name="softdesk-sync-dashboard"),
    path(
        "softdesk/ultimos-chamados/",
        views.SoftdeskUltimosChamadosMonitorView.as_view(),
        name="softdesk-ultimos-chamados-monitor",
    ),
    path(
        "softdesk/api/ultimos-chamados/status/",
        views.SoftdeskUltimosChamadosStatusJsonView.as_view(),
        name="softdesk-api-ultimos-chamados-status",
    ),
    path(
        "softdesk/api/ultimos-chamados/run/",
        views.SoftdeskUltimosChamadosRunNowView.as_view(),
        name="softdesk-api-ultimos-chamados-run",
    ),
    path(
        "softdesk/users-validation/",
        views.SoftdeskUsersValidationView.as_view(),
        name="softdesk-users-validation",
    ),
    path("softdesk/dossie/", views.SoftdeskDossieFetchView.as_view(), name="softdesk-dossie-fetch"),
    path("softdesk/api/chamados/", views.SoftdeskChamadosJsonView.as_view(), name="softdesk-api-chamados"),
    path("softdesk/api/sync-cycle/", views.SoftdeskSyncCycleView.as_view(), name="softdesk-api-sync-cycle"),
    path(
        "softdesk/api/sync-chamados-dossie/",
        views.SoftdeskChamadosDossieListSyncView.as_view(),
        name="softdesk-api-sync-chamados-dossie",
    ),
    path(
        "process-queue/<int:item_id>/",
        process_views.ProcessQueueItemView.as_view(),
        name="integration-process-queue-item",
    ),
]
