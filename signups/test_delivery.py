import json
import time
from datetime import timedelta
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.contrib.auth.models import User
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from directory.models import Project, Workspace

from . import delivery, services
from .models import Campaign, Delivery, Invitation, Member, Sender


@override_settings(DEMO_MODE=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class DeliveryTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create(username="staff", is_staff=True)
        self.client.force_login(self.owner)
        self.member = Member.objects.create(github_id=111)
        self.project = Project.objects.create(pk=1, full_name="demo/tool")
        self.now = timezone.now()
        self.c = Campaign.objects.create(
            title="Trial",
            purpose="Demo",
            slug="demo",
            owner=self.owner,
            ends_at=self.now + timedelta(days=3),
        )
        self.c.projects.add(self.project)
        self.data = dict(
            region="CA",
            language="English",
            project=self.project,
            proof_url=self.project.github + "/pull/1",
            channel="inbox",
            contact="",
        )
        self.network = self.enterContext(
            patch("requests.request", side_effect=AssertionError("No external HTTP"))
        )

    def register(self, **values):
        return services.register(self.member, self.c, self.data | values)

    def test_save_approve_reply_and_idempotency(self):
        r = self.register()
        url = f"/messages/{r.pk}/"
        self.assertContains(self.client.get(url), "撰写邀请")
        self.client.post(url, dict(action="save", body="Hello world"))
        self.assertContains(self.client.get("/messages/?state=draft"), "审核草稿")
        self.assertFalse(delivery.send_next())
        self.client.post(url, dict(action="queue", body="Hello world"))
        self.assertContains(self.client.get(url), "取消发送")
        self.assertTrue(delivery.send_next())
        self.assertFalse(delivery.send_next())
        self.assertEqual(Invitation.objects.get().message, "Hello world")
        self.assertContains(self.client.get("/messages/?state=threads"), "Hello world")
        with self.assertRaises(ValidationError):
            delivery.compose(self.owner, r.pk, "Again", self.now, ready=True)
        self.assertFalse(mail.outbox)

    def test_wait_withdraw_blocks_mail(self):
        reg = self.register(channel="email", contact="test@example.org")
        reg.confirmed_at = timezone.now()
        reg.save()
        item = delivery.compose(
            self.owner, reg.pk, "For your project", self.now + timedelta(hours=1), ready=True
        )
        self.assertFalse(delivery.send_next())
        session = self.client.session
        session["signup_member"] = self.member.pk
        session.save()
        self.client.post(self.c.get_absolute_url(), {"action": "withdraw"})
        item.refresh_from_db()
        reg.refresh_from_db()
        self.assertEqual(item.state, "cancelled")
        self.assertFalse(reg.encrypted_value)
        self.assertFalse(delivery.send_next())
        self.assertFalse(mail.outbox)

    def test_explicit_refusal_cancels_pending_and_rechecks_grant(self):
        reg = self.register()
        entry = delivery.compose(self.owner, reg.pk, "Invite", self.now, ready=True)
        delivery.hold_contact(self.member.github_id, "dm")
        entry.refresh_from_db()
        self.assertEqual(entry.state, "cancelled")
        self.assertFalse(reg.eligible)
        self.assertFalse(delivery.send_next())
        self.assertFalse(Invitation.objects.exists())

    def test_pause_then_consent_change(self):
        reg = self.register()
        item = delivery.compose(self.owner, reg.pk, "Invite", self.now, ready=True)
        Workspace.current()
        Workspace.objects.update(pause_delivery=True)
        self.assertFalse(delivery.send_next())
        with self.assertRaises(ValidationError):
            services.invite(self.owner, reg.pk, "Bypass")
        Workspace.objects.update(pause_delivery=False)
        reg.consent_at = timezone.now()
        reg.save()
        delivery.send_next()
        item.refresh_from_db()
        self.assertEqual(item.state, "cancelled")
        self.assertFalse(Invitation.objects.exists())

    def test_automatic_receipt_is_distinct_and_opt_in(self):
        self.register(request_receipt=True)
        self.assertFalse(Delivery.objects.exists())
        Workspace.current()
        Workspace.objects.update(confirmations=True)
        self.register()
        self.assertFalse(Delivery.objects.exists())
        reg = self.register(request_receipt=True)
        delivery.schedule_receipt(reg)
        self.assertEqual(Delivery.objects.count(), 1)
        delivery.send_next()
        self.assertEqual(set(reg.events.filter(is_receipt=True).values_list("kind", flat=True)), {"ready", "sent"})
        self.assertFalse(Invitation.objects.exists())
        delivery.compose(self.owner, reg.pk, "Invitation", self.now, ready=True)
        delivery.send_next()
        self.assertEqual(Invitation.objects.count(), 1)

    def test_owner_cannot_send_to_another_campaign(self):
        reg = self.register()
        item = delivery.compose(self.owner, reg.pk, "Invite", self.now)
        self.client.force_login(User.objects.create(username="other", is_staff=True))
        self.assertEqual(self.client.get(f"/messages/{reg.pk}/").status_code, 404)
        self.assertEqual(self.client.post(f"/messages/cancel/{item.pk}/").status_code, 404)
        self.assertNotContains(self.client.get("/messages/"), self.project.full_name)

    def test_ambiguous_result_never_resends(self):
        reg = self.register(channel="email", contact="test@example.org")
        reg.confirmed_at = timezone.now()
        reg.save()
        item = delivery.compose(self.owner, reg.pk, "Hi", self.now, ready=True)
        with patch("signups.delivery.send_mail", side_effect=TimeoutError("smtp details")):
            delivery.send_next()
        item.refresh_from_db()
        self.assertEqual(item.state, "unknown")
        self.assertNotIn("smtp details", item.reason)
        with self.assertRaises(ValidationError):
            delivery.compose(self.owner, reg.pk, "Hi", self.now, ready=True)
        self.assertFalse(delivery.send_next())

    def test_mail_sender_limits(self):
        reg = self.register(channel="email", contact="test@example.org")
        reg.confirmed_at = timezone.now()
        reg.save()
        account = Sender.objects.create(
            owner=self.owner,
            channel="email",
            identity="sender@example.org",
            enabled=True,
            name="Demo",
            daily_limit=1,
        )
        item = delivery.compose(self.owner, reg.pk, "Hello world", self.now, account, True)
        delivery.send_next()
        item.refresh_from_db()
        self.assertEqual(item.state, "sent")
        self.assertEqual(mail.outbox[0].to, ["test@example.org"])
        self.assertNotContains(self.client.get(f"/messages/{reg.pk}/"), "test@example.org")
        self.member = Member.objects.create(github_id=222)
        second = self.register(channel="email", contact="test2@example.org")
        second.confirmed_at = timezone.now()
        second.save()
        limited = delivery.compose(self.owner, second.pk, "Hello", self.now, account, True)
        delivery.send_next()
        limited.refresh_from_db()
        self.assertGreater(limited.run_at, timezone.now())
        self.assertEqual(second.events.get(kind="delayed").account, account.name)
        self.assertEqual(len(mail.outbox), 1)

    def test_telegram_only_binds_on_correct_private_event(self):
        sender = Sender.objects.create(
            owner=self.owner,
            identity="demo_bot",
            name="Demo",
            channel="telegram",
            enabled=True,
            credential=services.seal("fake"),
            verification=services.seal("check-secret"),
        )
        reg = self.register(
            channel="telegram", contact="@user_demo", share=True, bot_consent=True, bot=sender
        )
        code = services.social_reference(self.member, reg.pk)
        url = f"/integrations/bot/{sender.pk}/"
        event = {
            "message": {
                "chat": {"id": 444, "type": "group"},
                "from": {"id": 444, "username": "user_demo"},
                "text": f"/start {reg.pk}_{code}",
            }
        }

        def submit(key):
            return self.client.post(
                url, event, content_type="application/json", HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=key
            )

        self.assertEqual(submit("invalid").status_code, 403)
        self.assertEqual(submit("check-secret").status_code, 200)
        self.assertFalse(reg.eligible)
        event["message"]["chat"]["type"] = "private"
        submit("check-secret")
        reg.refresh_from_db()
        self.assertTrue(reg.eligible)
        self.assertEqual(services.unseal(reg.encrypted_chat), "444")
        with self.assertRaises(ValidationError):
            services.reveal_social(self.owner, reg.pk)
        item = delivery.compose(self.owner, reg.pk, "Test", self.now, sender, True)
        with patch("signups.bots.bot_request", return_value={"message_id": 1}) as send:
            delivery.send_next()
        item.refresh_from_db()
        self.assertEqual(item.state, "sent")
        self.assertEqual(send.call_args.args[3]["chat_id"], "444")
        event["message"]["text"] = f"/reply {reg.pk} Yes please"
        event["message"]["chat"]["id"] = event["message"]["from"]["id"] = 555
        submit("check-secret")
        self.assertIsNone(Invitation.objects.get().replied_at)
        event["message"]["chat"]["id"] = event["message"]["from"]["id"] = 444
        submit("check-secret")
        self.assertEqual(Invitation.objects.get().reply, "Yes please")
        event["message"]["text"] = f"/stop {reg.pk}"
        submit("check-secret")
        self.assertFalse(reg.eligible)
        self.assertEqual(
            list(reg.events.order_by("pk").values_list("kind", flat=True)),
            ["registered", "confirmed", "ready", "sent", "reply", "withdrawn"],
        )
        self.assertEqual(reg.events.get(kind="reply").account, sender.name)
        self.network.assert_not_called()

    def test_discord_signed_private_interaction(self):
        key = Ed25519PrivateKey.generate()
        sender = Sender.objects.create(
            owner=self.owner,
            identity="1234",
            channel="discord",
            enabled=True,
            name="Demo",
            verification=services.seal(key.public_key().public_bytes_raw().hex()),
        )
        reg = self.register(
            channel="discord", contact="user_demo", share=True, bot_consent=True, bot=sender
        )
        code = services.social_reference(self.member, reg.pk)
        payload = json.dumps(
            {
                "application_id": "1234",
                "type": 2,
                "context": 1,
                "user": {"username": "user_demo"},
                "channel_id": "777",
                "data": {"name": "bind", "options": [{"name": "code", "value": f"{reg.pk}_{code}"}]},
            }
        ).encode()
        stamp = str(int(time.time()))

        def submit(sig):
            return self.client.post(
                f"/integrations/bot/{sender.pk}/",
                payload,
                content_type="application/json",
                HTTP_X_SIGNATURE_ED25519=sig,
                HTTP_X_SIGNATURE_TIMESTAMP=stamp,
            )

        self.assertEqual(submit("00" * 64).status_code, 401)
        self.assertFalse(reg.eligible)
        self.assertEqual(submit(key.sign(stamp.encode() + payload).hex()).status_code, 200)
        self.assertTrue(reg.eligible)
