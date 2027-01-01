from django.contrib import admin
from featureflags.admin import OperationsOnlyAdminMixin

from integrations.models import ExternalGroup


@admin.register(ExternalGroup)
class ExternalGroupAdmin(OperationsOnlyAdminMixin, admin.ModelAdmin):
    operations_extra_permissions = (
        "featureflags.view_featuregroup",
        "featureflags.change_featuregroup",
    )
    list_display = ("gid", "provider", "targets", "is_enabled")
    list_editable = ("is_enabled",)
    list_filter = ("is_enabled",)
    search_fields = ("gid", "feature_groups__name", "feature_groups__slug")
    filter_horizontal = ("feature_groups",)

    def get_readonly_fields(self, request, obj=None):
        # Renaming an identity would silently transfer its existing members.
        return ("provider", "gid") if obj else ()

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("feature_groups")

    @admin.display(description="Группы таргетирования")
    def targets(self, obj):
        return ", ".join(group.name for group in obj.feature_groups.all())
