"""Outreach workflows. Synthetic participants; never contact external providers."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from signups import delivery, services
from signups.models import (
    Campaign,
    ContactEvent,
    Delivery,
    Invitation,
    ManualAccount,
    Member,
    MessageTemplate,
    Sender,
)

from .models import CommunityLink, Project, Workspace


@override_settings(DEMO_MODE=False, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class OutreachTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create(username="owner", is_staff=True)
        self.other = User.objects.create(username="other", is_staff=True)
        self.client.force_login(self.owner)
        self.now = timezone.now()
        self.project = Project.objects.create(pk=1, full_name="demo/project")
        self.campaign = Campaign.objects.create(
            title="Interview",
            slug="invite",
            purpose="A short call",
            owner=self.owner,
            ends_at=self.now + timedelta(days=2),
        )
        self.campaign.projects.add(self.project)
        self.member = Member.objects.create(github_id=81)
        self.link = CommunityLink.objects.create(
            project=self.project,
            platform="linkedin",
            status="approved",
            checked_at=self.now,
            url="https://example.org/team",
            source_url="https://example.org",
            kind="social_profile",
            purpose="向项目团队咨询活动许可",
        )
        self.community = reverse("community_contact", args=[self.campaign.pk, self.link.pk])
        self.account = ManualAccount.objects.create(
            owner=self.owner, channel="linkedin", name="项目组", identity="our-team"
        )
        self.template = MessageTemplate.objects.create(
            owner=self.owner,
            name="个人邀请",
            text="Hello {{project}} · {{ campaign }}: {{signup_url}}",
        )
        Workspace.objects.create(pk=1, translate=False)
        self.enterContext(patch("requests.request", side_effect=AssertionError("No network")))

    def register(self, **values):
        data = {
            "project": self.project,
            "proof_url": self.project.github + "/pull/1",
            "region": "",
            "language": "English",
            "channel": "inbox",
            "contact": "",
        }
        reg = services.register(self.member, self.campaign, data | values)
        self.compose = reverse("compose", args=[reg.pk])
        self.result = reverse("contact_result", args=[reg.pk])
        return reg

    def manual(self, **extra):
        return {
            "kind": "manual",
            "account": self.account.pk,
            "template": self.template.pk,
            "confirm": "yes",
            "version": self.link.updated_at.isoformat(),
            **extra,
        }

    def kinds(self):
        return list(ContactEvent.objects.order_by("pk").values_list("kind", flat=True))

    def as_member(self, action, **data):
        session = self.client.session
        session["signup_member"] = self.member.pk
        session.save()
        return self.client.post(self.campaign.get_absolute_url(), {"action": action, **data})

    def test_account_pool_is_private_and_never_exposes_manual_accounts_to_bots(self):
        data = {"action": "manual_new", "channel": "discord", "name": "研究组", "identity": "our-group"}
        url = reverse("accounts")
        for _ in range(2):
            self.client.post(url, data)
        for identity in (
            "https://example.org/profile?token=bad",
            "https://user:password@example.org",
            "secret with spaces",
        ):
            self.client.post(url, data | {"identity": identity})
        self.assertEqual(ManualAccount.objects.count(), 2)
        self.assertFalse(Sender.objects.exists())
        self.assertContains(self.client.get(url), "我的账号 · 2")
        self.assertNotContains(self.client.get(url, {"channel": "discord"}), "our-team")
        self.assertNotContains(self.client.get(self.community), "our-group")
        self.client.post(url, {"id": self.account.pk, "action": "manual_disable"})
        self.assertNotContains(self.client.get(self.community), "our-team")
        self.assertEqual(self.client.post(self.community, self.manual()).status_code, 404)
        self.client.post(url, {"id": self.account.pk, "action": "manual_enable"})
        self.assertContains(self.client.get(self.community), "our-team")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(url), "our-team")
        self.assertEqual(
            self.client.post(url, {"id": self.account.pk, "action": "manual_remove"}).status_code, 404
        )
        self.assertNotContains(self.client.get(reverse("start")), self.campaign.title)
        self.assertEqual(self.client.get(self.community).status_code, 404)

    def test_templates_edit_preview_and_owner_isolation(self):
        url = reverse("templates")
        data = {"name": "定向模板", "channel": "inbox", "body": "{{purpose}} <b>{{project}}</b>"}
        for bad in ("{{email}}", "{{project.title}}", "{{project", "{{__class__}}"):
            self.assertContains(self.client.post(url, data | {"body": bad}), "未知或未闭合")
        self.assertEqual(MessageTemplate.objects.count(), 1)
        self.client.post(url, data)
        row = MessageTemplate.objects.get(name=data["name"])
        self.assertContains(self.client.get(url, {"edit": row.pk}), "编辑模板")
        self.register()
        view = self.client.get(self.compose, secure=True)
        self.assertContains(view, "A short call &lt;b&gt;demo/project&lt;/b&gt;")
        self.assertContains(view, "Hello demo/project · Interview: https://testserver/join/invite/")
        self.assertNotContains(self.client.get(self.community), data["name"])
        self.client.post(url, data | {"id": row.pk, "channel": "telegram"})
        self.assertNotContains(self.client.get(self.compose), data["name"])
        self.client.post(self.compose, {"action": "queue", "body": "invalid", "template": row.pk})
        self.client.post(self.compose, {"action": "queue", "body": "{{project}}"})
        self.assertFalse(Delivery.objects.exists())
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url, data | {"id": row.pk}).status_code, 404)
        self.assertEqual(self.client.post(url, {"delete": row.pk}).status_code, 404)
        self.assertNotContains(self.client.get(url), data["name"])

    def test_history_records_transitions_not_bodies_and_survives_withdrawal(self):
        reg = self.register()
        data = {
            "template": self.template.pk,
            "body": "Private body",
            "grant": reg.consent_at.isoformat(),
        }
        self.client.post(self.compose, data | {"action": "save"})
        self.client.post(self.compose, data | {"action": "queue"})
        self.client.post(reverse("templates"), {"delete": self.template.pk})
        self.assertTrue(delivery.send_next())
        self.assertEqual(Invitation.objects.get().message, data["body"])
        self.assertEqual(reg.events.get(kind="sent").template_name, "个人邀请")
        for _ in range(2):
            self.as_member("reply", reply="Private reply")
        self.assertEqual(self.kinds(), ["registered", "confirmed", "draft", "ready", "sent", "reply"])
        self.client.post(
            self.result, {"grant": data["grant"], "kind": "scheduled", "note": "下周二讨论"}
        )
        self.assertNotIn("下周二讨论", reg.events.get(kind="scheduled").encrypted_note)
        history = self.client.get(reverse("contact_log"))
        self.assertContains(history, "下周二讨论")
        self.assertContains(history, "沟通详情")
        self.assertNotContains(history, "Private body")
        self.assertNotContains(history, "Private reply")
        self.assertIn("no-store", history.headers["Cache-Control"])
        self.as_member("withdraw")
        history = self.client.get(reverse("contact_log"))
        self.assertContains(history, "已撤回授权")
        self.assertNotContains(history, "下周二讨论")
        self.assertFalse(reg.events.exclude(encrypted_note="").exists())
        self.assertEqual(
            self.client.post(self.result, {"kind": "note", "note": "test"}).status_code, 404
        )
        self.as_member("delete")
        self.assertFalse(ContactEvent.objects.exists())

    def test_one_time_disclosure_is_distinct_from_contact(self):
        handle = "private-example"
        reg = self.register(channel="linkedin", contact=handle, share=True)
        services.confirm_social(
            self.owner, reg.pk, services.social_reference(self.member, reg.pk), handle
        )
        data = self.manual(grant=reg.consent_at.isoformat())
        self.client.post(self.result, data)
        self.assertNotIn("manual", self.kinds())
        services.reveal_social(self.owner, reg.pk)
        self.assertEqual(self.kinds(), ["registered", "confirmed", "disclosed"])
        self.assertContains(self.client.get(self.compose), "站外文案")
        self.client.post(self.result, data | {"confirm": ""})
        self.assertNotIn("manual", self.kinds())
        self.client.post(self.result, data)
        self.client.post(self.result, data)
        self.assertEqual(self.kinds().count("manual"), 1)
        self.assertFalse(Delivery.objects.exists())
        self.assertContains(self.client.get(reverse("inbox")), "人工已联系")
        self.assertNotContains(self.client.get(self.compose), "站外文案")
        self.assertNotContains(self.client.get(reverse("contact_log")), handle)
        self.assertFalse(mail.outbox)

    def test_community_requires_fresh_approval_and_matching_open_campaign(self):
        self.assertContains(
            self.client.get(reverse("start"), {"project": self.project.pk}), self.link.purpose
        )
        bad = [
            {"status": "pending"},
            {"missing": True},
            {"purpose": ""},
            {"checked_at": self.now - timedelta(days=31)},
        ]
        for change in bad:
            CommunityLink.objects.filter(pk=self.link.pk).update(**change)
            self.assertEqual(self.client.post(self.community, self.manual()).status_code, 404)
            self.link.save()
        self.client.post(self.community, self.manual(version="stale"))
        self.campaign.projects.clear()
        self.assertEqual(self.client.get(self.community).status_code, 404)
        self.campaign.projects.add(self.project)
        self.campaign.active = False
        self.campaign.save()
        self.assertEqual(self.client.post(self.community, self.manual()).status_code, 404)
        self.assertFalse(ContactEvent.objects.exists())

    def test_community_manual_outcomes_filters_and_anti_replay(self):
        account = ManualAccount.objects.create(
            owner=self.other, channel="linkedin", name="other", identity="other"
        )
        alt = ManualAccount.objects.create(
            owner=self.owner, channel="x", name="other", identity="other"
        )
        for foreign in (account, alt):
            self.assertEqual(
                self.client.post(self.community, self.manual(account=foreign.pk)).status_code, 404
            )
        template = MessageTemplate.objects.create(owner=self.other, name="not-mine", text="hidden")
        self.client.post(self.community, self.manual(template=template.pk))
        self.client.post(self.community, self.manual(kind="sent"))
        self.client.post(self.community, self.manual(kind="note", note="x" * 501))
        self.client.post(self.community, self.manual(kind="external_reply"))
        self.client.post(self.community, self.manual(confirm="no"))
        Workspace.objects.update(pause_delivery=True)
        self.client.post(self.community, self.manual())
        self.assertFalse(ContactEvent.objects.exists())
        Workspace.objects.update(pause_delivery=False)
        for _ in range(2):
            self.client.post(self.community, self.manual(note="仅站外记录", body="Not stored"))
        self.assertEqual(self.kinds(), ["manual"])
        self.account.delete()
        self.template.delete()
        self.assertFalse(Delivery.objects.exists())
        self.assertFalse(mail.outbox)
        for kind in ("external_reply", "scheduled", "declined", "note"):
            self.client.post(
                self.community,
                {"kind": kind, "note": "跟进", "version": self.link.updated_at.isoformat()},
            )
        self.assertEqual(self.kinds(), ["manual", "external_reply", "scheduled", "declined"])
        url = reverse("contact_log")
        result = self.client.get(url, {"kind": "manual", "q": "项目组", "channel": "linkedin"})
        self.assertEqual(result.context["rows"].paginator.count, 1)
        self.assertContains(result, self.community)
        self.assertContains(result, "模板：个人邀请")
        self.assertContains(result, "仅站外记录")
        self.assertNotContains(result, "Not stored")
        self.assertNotContains(result, "our-team")
        self.assertNotContains(self.client.get(url, {"channel": "x"}), "仅站外记录")
        self.client.force_login(self.other)
        self.assertFalse(self.client.get(url).context["rows"].paginator.count)

    def test_declining_cancels_waiting_invite_without_a_second_send(self):
        reg = self.register()
        delivery.compose(self.owner, reg.pk, "Hi", self.now, ready=True)
        self.client.post(self.result, {"grant": reg.consent_at.isoformat(), "kind": "declined"})
        self.assertFalse(reg.eligible)
        self.assertFalse(delivery.send_next())
        self.assertEqual(self.kinds()[-2:], ["declined", "cancelled"])
        self.assertEqual(self.client.get(self.compose).status_code, 404)

    def test_changed_grant_rejects_stale_forms_and_hides_old_notes(self):
        reg = self.register()
        data = {"grant": reg.consent_at.isoformat(), "kind": "note", "note": "旧跟进"}
        self.client.post(self.result, data)
        delivery.compose(self.owner, reg.pk, "Hello", self.now, ready=True)
        self.register()
        self.assertIn("cancelled", self.kinds())
        self.client.post(self.result, data)
        self.client.post(self.compose, {"action": "queue", "body": "Hello", "grant": data["grant"]})
        self.assertFalse(reg.deliveries.exists())
        self.assertEqual(reg.events.filter(kind="note").count(), 1)
        self.assertNotContains(self.client.get(reverse("contact_log")), "旧跟进")
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(self.result, data).status_code, 404)
        self.assertEqual(self.client.get(reverse("contact_log")).context["rows"].paginator.count, 0)

    def test_sender_counts_cancel_and_ambiguous_result(self):
        reg = self.register(channel="email", contact="private@example.org")
        reg.confirmed_at = self.now
        reg.save()
        sender = Sender.objects.create(
            owner=self.owner, name="Mail", channel="email", identity="from@example.org", enabled=True
        )
        delivery.compose(self.owner, reg.pk, "Hi", self.now, sender, ready=True)
        self.assertContains(self.client.get(reverse("accounts")), "队列 1 条")
        self.client.post(reverse("accounts"), {"action": "disable", "id": sender.pk})
        self.assertEqual(reg.events.get(kind="cancelled").account, "Mail")
        delivery.compose(self.owner, reg.pk, "Hi", self.now, ready=True)
        with patch("signups.delivery.send_mail", side_effect=TimeoutError("private@example.org")):
            self.assertTrue(delivery.send_next())
        self.assertEqual(reg.events.get(kind="unknown").account, "系统 SMTP")
        self.assertNotContains(self.client.get(reverse("contact_log")), "private@example.org")
        self.assertFalse(delivery.send_next())

    def test_access_limits_and_empty_start(self):
        self.client.force_login(self.other)
        self.assertContains(self.client.get(reverse("start")), "还没有进行中的活动")
        self.assertEqual(
            self.client.get(reverse("start"), {"campaign": self.campaign.pk}).status_code, 404
        )
        self.client.logout()
        for path in (reverse("start"), reverse("contact_log"), self.community):
            self.assertEqual(self.client.get(path).status_code, 302)
