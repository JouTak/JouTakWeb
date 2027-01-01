"""Verified memberships, independent of manual FeatureGroup.members."""

from datetime import timedelta

from django.db.models import F
from django.utils import timezone

from integrations.models import ExternalAccountSnapshot, ExternalGroup

GROUP_TTL = timedelta(hours=1)


def replace_groups(snapshot: ExternalAccountSnapshot, gids: list[str]) -> None:
    """Caller holds the snapshot write lock in the profile transaction."""
    provider = snapshot.account.provider
    unique = sorted(set(gids))
    groups = ExternalGroup.objects.filter(provider=provider, gid__in=unique)
    missing = set(unique).difference(groups.values_list("gid", flat=True))
    if missing:
        # Concurrent discoveries of the same GID share a single mapping.
        ExternalGroup.objects.bulk_create(
            [
                ExternalGroup(provider=provider, gid=gid)
                for gid in sorted(missing)
            ],
            ignore_conflicts=True,
        )
    snapshot.groups.set(groups)


def _valid_memberships(**filters):
    return ExternalAccountSnapshot.objects.filter(
        **filters,
        authorization_required=False,
        synced_at__gt=timezone.now() - GROUP_TTL,
        groups__is_enabled=True,
        groups__provider=F("account__provider"),
    )


def mapped_user_ids(group_id):
    return _valid_memberships(groups__feature_groups=group_id).values_list(
        "account__user_id", flat=True
    )


def mapped_group_ids(user_id, *, snapshot_id=None):
    snapshots = _valid_memberships(
        account__user_id=user_id, groups__feature_groups__isnull=False
    )
    if snapshot_id is not None:
        snapshots = snapshots.filter(pk=snapshot_id)
    return snapshots.values_list("groups__feature_groups", flat=True)
