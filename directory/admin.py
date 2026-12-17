from django.contrib import admin

from .models import Project, ReviewLog, SyncJob


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Project)
class ProjectAdmin(ReadOnlyAdmin):
    list_display = ("full_name", "language", "stars", "active", "synced_at")
    search_fields = ("full_name",)
    list_filter = ("active", "sample")


@admin.register(ReviewLog)
class ReviewLogAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "reviewer", "link_id", "status", "purpose")
    list_filter = ("status", "reviewer")


@admin.register(SyncJob)
class SyncJobAdmin(ReadOnlyAdmin):
    list_display = ("created_at", "mode", "query", "status", "finished_at")
    list_filter = ("status",)
