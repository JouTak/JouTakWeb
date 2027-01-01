from django.apps import AppConfig


class IntegrationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "integrations"
    verbose_name = "Внешние интеграции"

    def ready(self):
        from django.db.models.signals import post_migrate  # noqa: PLC0415

        from integrations import signals  # noqa: PLC0415,F401

        post_migrate.connect(
            ensure_schedule, dispatch_uid="integrations.revocations"
        )


def ensure_schedule(sender, **kwargs):
    if sender.label != "django_q":
        return
    schedule = sender.apps.get_model("django_q", "Schedule")
    schedule.objects.get_or_create(
        name="nextcloud-revocations",
        defaults={
            "func": "integrations.tasks.dispatch_revocations",
            "cluster": "integrations",
            "schedule_type": schedule.MINUTES,
            "minutes": 1,
            "repeats": -1,
        },
    )
    schedule.objects.get_or_create(
        name="nextcloud-sync",
        defaults={
            "func": "integrations.tasks.dispatch_sync",
            "cluster": "integrations",
            "schedule_type": schedule.MINUTES,
            "minutes": 1,
            "repeats": -1,
        },
    )
