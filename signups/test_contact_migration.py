"""Exercise migration against a disposable copy of the previous schema only."""

from datetime import timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class ContactUpgradeTests(TransactionTestCase):
    def test_import_only_observed_events_and_keep_originals(self):
        executor = MigrationExecutor(connection)
        before = [("signups", "0004_contact_preferences")]
        after = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(after))
        executor.migrate(before)
        old = executor.loader.project_state(before).apps
        now = timezone.now()
        owner = old.get_model("auth", "User").objects.create(username="staff")
        project = old.get_model("directory", "Project").objects.create(pk=1, full_name="demo/project")
        campaign = old.get_model("signups", "Campaign").objects.create(
            owner=owner,
            title="Private",
            slug="old",
            purpose="Interview",
            ends_at=now + timedelta(days=1),
        )
        campaign.projects.add(project)
        old.get_model("signups", "MessageTemplate").objects.create(owner=owner, name="Old", text="Hi")
        registrations = []
        for n in range(3):
            member = old.get_model("signups", "Member").objects.create(github_id=20 + n)
            reg = old.get_model("signups", "Registration").objects.create(
                member=member,
                campaign=campaign,
                project=project,
                channel="linkedin" if n == 1 else "inbox",
                consent_at=now,
                consent_owner_id=owner.pk,
                consent_purpose=campaign.purpose,
                expires_at=campaign.ends_at,
                verified_at=now,
                confirmed_at=now,
                disclosed_at=now if n == 1 else None,
                encrypted_value="private",
            )
            registrations.append(reg.pk)
            if n != 1:
                old.get_model("signups", "Delivery").objects.create(
                    registration=reg,
                    channel="inbox",
                    body="Original text",
                    state="draft" if n else "sent",
                    purpose="invite",
                    consent_at=now,
                    submitted_at=None if n else now,
                )
            if n != 2:
                old.get_model("signups", "Invitation").objects.create(
                    registration=reg,
                    message="Original text",
                    sent_at=now,
                    replied_at=None if n else now,
                )
        MigrationExecutor(connection).migrate(after)
        from .models import ContactEvent, Delivery, MessageTemplate, Registration

        self.assertEqual(MessageTemplate.objects.get().channel, "")
        self.assertEqual(Delivery.objects.get(state="draft").body, "Original text")
        self.assertEqual(Registration.objects.filter(encrypted_value="private").count(), 3)
        self.assertEqual(ContactEvent.objects.filter(kind="sent").count(), 1)
        self.assertEqual(ContactEvent.objects.get(kind="reply").registration_id, registrations[0])
        self.assertEqual(ContactEvent.objects.get(kind="disclosed").registration_id, registrations[1])
        self.assertEqual(ContactEvent.objects.get(kind="draft").registration_id, registrations[2])
        self.assertFalse(ContactEvent.objects.exclude(encrypted_note="").exists())
        self.assertNotIn("Original text", str(list(ContactEvent.objects.values())))
        self.assertNotIn("private", str(list(ContactEvent.objects.values())))
