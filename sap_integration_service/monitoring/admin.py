from django.contrib import admin

from monitoring.models import SoftdeskUserSyncValidationLog


@admin.register(SoftdeskUserSyncValidationLog)
class SoftdeskUserSyncValidationLogAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "company_id",
        "status",
        "updated",
        "unchanged",
        "not_found",
        "skipped",
        "started_at",
        "finished_at",
    )
    list_filter = ("status", "company_id", "started_at")
    search_fields = ("company_id", "requested_by", "error_detail")
    readonly_fields = (
        "company_id",
        "status",
        "requested_by",
        "started_at",
        "finished_at",
        "total_api",
        "updated",
        "unchanged",
        "not_found",
        "skipped",
        "error_detail",
        "errors_sample",
        "result_payload",
    )
