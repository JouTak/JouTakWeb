from datetime import timedelta
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from integrations.models import ExternalAccountSnapshot, ExternalGroup
from integrations.services.groups import replace_groups

from featureflags.models import (
    FeatureDefinition,
    FeatureGroup,
    FeatureRule,
    FeatureRuleType,
)
from featureflags.registry import DESIGN_TESTER_GROUP_SLUG
from featureflags.services import (
    RequestEvaluationContext,
    effective_groups,
    effective_member_count,
    evaluate_many,
)


class ExternalGroupTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="tester")
        account = SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="nc"
        )
        self.snapshot = ExternalAccountSnapshot.objects.create(
            account=account, synced_at=timezone.now(), encrypted_data=b"opaque"
        )
        self.group = FeatureGroup.objects.get(slug=DESIGN_TESTER_GROUP_SLUG)
        self.dev = ExternalGroup.objects.create(gid="develop", is_enabled=True)
        replace_groups(self.snapshot, ["develop", "develop", "EVENTS"])
        self.feature = FeatureDefinition.objects.get(
            key="site_itmocraft_page_version"
        )
        self.feature.rules.all().delete()
        FeatureRule.objects.create(
            feature=self.feature,
            name="test",
            rule_type=FeatureRuleType.GROUP,
            value="v2",
            group_ids=[self.group.pk],
        )

    def decision(self):
        return evaluate_many(
            RequestEvaluationContext(user=self.user), [self.feature.key]
        )[self.feature.key]

    def test_exact_gid_many_to_many_and_immediate_remapping(self):
        alias = ExternalGroup.objects.create(gid="DEV", is_enabled=True)
        alias.feature_groups.add(self.group)
        self.assertEqual(self.decision(), "legacy")
        other = FeatureGroup.objects.create(name="Extra", slug="extra")
        self.dev.feature_groups.add(self.group, other)
        self.assertEqual(self.decision(), "v2")
        self.assertFalse(self.group.members.filter(pk=self.user.pk).exists())
        events = ExternalGroup.objects.get(gid="EVENTS")
        events.is_enabled = True
        events.save()
        events.feature_groups.add(self.group)
        self.assertCountEqual(
            effective_groups(self.user.pk), [self.group, other]
        )
        self.dev.feature_groups.clear()
        self.assertEqual(self.decision(), "v2")
        replace_groups(self.snapshot, ["develop"])
        self.assertEqual(self.decision(), "legacy")

    def test_toggle_preserves_mapping_sync_and_manual_access(self):
        events = ExternalGroup.objects.get(gid="EVENTS")
        self.assertFalse(events.is_enabled)
        events.feature_groups.add(self.group)
        self.assertEqual(self.decision(), "legacy")
        self.assertEqual(effective_member_count(self.group), 0)
        events.is_enabled = True
        events.save()
        self.assertEqual(self.decision(), "v2")
        events.is_enabled = False
        events.save()
        replace_groups(self.snapshot, ["EVENTS"])
        self.assertEqual(self.decision(), "legacy")
        self.assertEqual(self.snapshot.groups.get(), events)
        self.assertEqual(events.feature_groups.get(), self.group)
        self.group.members.add(self.user)
        self.assertEqual(self.decision(), "v2")
        self.assertEqual(effective_member_count(self.group), 1)

    def test_ttl_without_worker_manual_overlap_and_revocation(self):
        self.dev.feature_groups.add(self.group)
        self.group.members.add(self.user)
        self.assertEqual(effective_member_count(self.group), 1)
        self.group.members.remove(self.user)
        self.assertEqual(effective_member_count(self.group), 1)
        self.assertEqual(self.decision(), "v2")
        deadline = self.snapshot.synced_at + timedelta(hours=1)
        with patch(
            "integrations.services.groups.timezone.now", return_value=deadline
        ):
            self.assertEqual(self.decision(), "legacy")
            self.group.members.add(self.user)
            self.assertEqual(self.decision(), "v2")
        self.group.members.remove(self.user)
        ExternalAccountSnapshot.objects.update(authorization_required=True)
        self.assertEqual(self.decision(), "legacy")

    def test_group_decision_does_not_become_sticky(self):
        feature, _ = FeatureDefinition.objects.update_or_create(
            key="profile_personalization_ui",
            defaults={
                "kind": "boolean",
                "default_value": "false",
                "active": True,
                "sticky_assignment": True,
            },
        )
        feature.rules.all().delete()
        FeatureRule.objects.create(
            feature=feature,
            name="test",
            rule_type=FeatureRuleType.GROUP,
            value="true",
            group_ids=[self.group.pk],
        )
        self.dev.feature_groups.add(self.group)
        self.feature = feature
        self.assertTrue(self.decision())
        self.assertFalse(feature.assignments.exists())
        self.dev.feature_groups.clear()
        self.assertFalse(self.decision())

    def test_no_cross_user_or_cross_provider_grants(self):
        self.dev.feature_groups.add(self.group)
        other = get_user_model().objects.create_user(username="other")
        self.assertFalse(effective_groups(other.pk).exists())
        ExternalGroup.objects.filter(pk=self.dev.pk).update(provider="other")
        self.assertEqual(self.decision(), "legacy")
