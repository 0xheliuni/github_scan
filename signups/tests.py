import re
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone

from directory.models import Project

from .github import verify_pr
from .models import Campaign, Member, Registration
from .services import confirm_social, invite, reveal_social, social_reference


@override_settings(DEMO_MODE=True, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class SignupTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = get_user_model().objects.create_user("operator")
        self.project = Project.objects.create(pk=123, full_name="demo/tools", sample=True)
        self.campaign = Campaign.objects.create(
            owner=self.owner,
            slug="example",
            title="Test",
            purpose="Interview",
            ends_at=timezone.now() + timedelta(days=12),
        )
        self.campaign.projects.add(self.project)
        self.url = self.campaign.get_absolute_url()
        self.data = {
            "action": "register",
            "project": 123,
            "proof_url": "https://github.com/demo/tools/pull/1",
            "region": "ca",
            "language": "English",
            "channel": "inbox",
            "proof_consent": "on",
            "contact_consent": "on",
        }

    def signup(self, **overrides):
        self.assertContains(self.client.get(self.url), "Use demo contributor")
        self.assertContains(self.post("demo"), "Your contribution")
        response = self.client.post(self.url, self.data | overrides, follow=True)
        self.assertEqual(response.status_code, 200)
        return Registration.objects.get()

    def post(self, action, **kw):
        return self.client.post(self.url, {"action": action, **kw}, follow=True)

    def test_inbox_and_withdraw(self):
        reg = self.signup(contact="ignored@example.com")
        self.assertEqual((reg.encrypted_value, reg.region), ("", "CA"))
        self.assertTrue(reg.eligible)
        self.assertContains(self.client.get(self.url), "Registration confirmed")
        item = invite(self.owner, reg.pk, "Interview this week?")
        self.assertContains(self.client.get(self.url), item.message)
        with self.assertRaises(ValidationError):
            invite(self.owner, reg.pk, "Again?")
        self.post("reply", reply="Yes!")
        item.refresh_from_db()
        self.assertEqual(item.reply, "Yes!")
        self.post("withdraw")
        self.assertFalse(reg.eligible)
        self.assertEqual(self.post("reply", reply="No").status_code, 403)
        self.post("delete")
        self.assertFalse(Member.objects.exists())

    def test_permissions_and_scope(self):
        reg = self.signup()
        with self.assertRaises(PermissionDenied):
            invite(get_user_model().objects.create_user("other"), reg.pk, "Hello")
        self.campaign.projects.clear()
        self.assertFalse(reg.eligible)
        self.campaign.projects.add(self.project)
        self.campaign.purpose = "Other purpose"
        self.campaign.save()
        self.assertFalse(reg.eligible)
        self.campaign.purpose = "Interview"
        self.campaign.save()
        self.assertTrue(reg.eligible)
        self.post("stop")
        with self.assertRaises(ValidationError):
            invite(self.owner, reg.pk, "Hi")

    def test_pending_social_and_edit(self):
        reg = self.signup(channel="instagram", contact="sample_username", share="on")
        self.assertNotIn("sample_username", reg.encrypted_value)
        self.assertFalse(reg.eligible)
        self.assertNotContains(self.client.get(self.url), "sample_username")
        response = self.post("preview", channel="linkedin")
        self.assertContains(response, "linkedin.com/in/demo-example")
        self.assertContains(response, 'value="linkedin" selected')
        self.client.post(self.url, self.data)
        self.assertTrue(reg.eligible)
        self.assertEqual(Registration.objects.count(), 1)

    def test_social_confirmation_and_single_disclosure(self):
        value = "https://www.linkedin.com/in/example"
        reg = self.signup(channel="linkedin", contact=value, share="on")
        self.assertEqual(reg.share_consent_at, reg.consent_at)
        self.assertEqual(reg.social_expires_at - reg.consent_at, timedelta(days=1))
        self.assertTrue(Registration.objects.pending_social().filter(pk=reg.pk).exists())
        ref = social_reference(reg.member, reg.pk)
        self.assertRegex(ref, "^[A-Z2-7]{12}$")
        self.assertContains(self.client.get(self.url), ref)
        self.assertIsNone(social_reference(Member.objects.create(github_id=101), reg.pk))
        other = get_user_model().objects.create_user("other")
        with self.assertRaises(PermissionDenied):
            confirm_social(other, reg.pk, ref, value)
        with self.assertRaises(ValidationError):
            confirm_social(self.owner, reg.pk, ref, value + "-imposter")
        with self.assertRaises(ValidationError):
            confirm_social(self.owner, reg.pk, "wrong", value)
        with self.assertRaises(ValidationError):
            reveal_social(self.owner, reg.pk)
        self.assertFalse(reg.eligible)
        confirmed = confirm_social(self.owner, reg.pk, ref, value)
        self.assertTrue(confirmed.eligible)
        self.assertFalse(Registration.objects.pending_social().exists())
        self.assertNotContains(self.client.get(self.url), ref)
        with self.assertRaises(ValidationError):
            confirm_social(self.owner, reg.pk, ref, value)
        with self.assertRaises(ValidationError):
            invite(self.owner, reg.pk, "Please join")
        with self.assertRaises(PermissionDenied):
            reveal_social(other, reg.pk)
        self.assertEqual(reveal_social(self.owner, reg.pk), value)
        reg.refresh_from_db()
        self.assertEqual(reg.invitation.sent_at, reg.disclosed_at)
        self.assertNotIn(value, reg.invitation.message)
        self.assertContains(self.client.get(self.url), "one-time disclosure")
        with self.assertRaises(ValidationError):
            reveal_social(self.owner, reg.pk)
        self.assertFalse(mail.outbox)

    def test_social_reference_expiry_edits_and_withdrawal(self):
        profile = dict(channel="discord", contact="demo_sender", share="on")
        reg = self.signup(**profile)
        ref = social_reference(reg.member, reg.pk)
        self.client.post(self.url, self.data | profile)
        self.assertNotEqual(ref, social_reference(reg.member, reg.pk))
        with self.assertRaises(ValidationError):
            confirm_social(self.owner, reg.pk, ref, "demo_sender")
        replacement = social_reference(reg.member, reg.pk)
        Registration.objects.filter(pk=reg.pk).update(social_expires_at=timezone.now())
        self.assertIsNone(social_reference(reg.member, reg.pk))
        with self.assertRaises(ValidationError):
            confirm_social(self.owner, reg.pk, replacement, "demo_sender")
        self.client.post(self.url, self.data | profile)
        current = social_reference(reg.member, reg.pk)
        self.post("withdraw")
        self.assertIsNone(social_reference(reg.member, reg.pk))
        with self.assertRaises(ValidationError):
            confirm_social(self.owner, reg.pk, current, "demo_sender")

    def test_social_share_consent_is_required_and_rechecked(self):
        self.post("demo")
        self.client.post(self.url, self.data | dict(channel="discord", contact="username"))
        self.assertFalse(Registration.objects.exists())
        self.client.post(self.url, self.data | dict(channel="discord", contact="username", share="on"))
        reg = Registration.objects.get()
        confirm_social(self.owner, reg.pk, social_reference(reg.member, reg.pk), "username")
        Registration.objects.filter(pk=reg.pk).update(share_consent_at=None)
        self.assertFalse(reg.eligible)
        with self.assertRaises(ValidationError):
            reveal_social(self.owner, reg.pk)
        Registration.objects.filter(pk=reg.pk).update(share_consent_at=reg.consent_at)
        self.post("stop")
        with self.assertRaises(ValidationError):
            reveal_social(self.owner, reg.pk)

    def test_email_requires_validation(self):
        reg = self.signup(channel="email", contact="test@example.org")
        self.assertFalse(reg.eligible)
        response = self.post("send_code")
        code = re.search(r"Demo code: (\d{8})", response.content.decode())[1]
        self.post("confirm_code", code="wrong")
        self.assertFalse(reg.eligible)
        self.post("confirm_code", code=code)
        self.assertTrue(reg.eligible)
        invite(self.owner, reg.pk, "Hi!")
        self.assertFalse(mail.outbox)

    def test_consent_and_login(self):
        self.assertEqual(self.post("preview").status_code, 403)
        self.post("demo")
        self.client.post(self.url, self.data | {"proof_consent": ""})
        self.client.post(self.url, self.data | {"contact_consent": ""})
        self.client.post(self.url, self.data | {"proof_url": "https://example.org/demo/tools/pull/1"})
        self.assertFalse(Registration.objects.exists())

    @override_settings(DEMO_MODE=False, GITHUB_CLIENT_ID="test", GITHUB_CLIENT_SECRET="test")
    @patch("signups.github.requests.post")
    @patch("signups.github.requests.get")
    def test_login_and_pr(self, get, post):
        self.project.sample = False
        self.project.save()
        self.assertEqual(self.post("demo").status_code, 403)
        callback = "/join/oauth/callback/"
        self.assertEqual(self.client.get(callback, {"state": "bad", "code": "x"}).status_code, 400)
        self.client.post(self.url, {"action": "login"})
        state = self.client.session["join_oauth"]["state"]
        post.return_value.status_code = get.return_value.status_code = 200
        post.return_value.json.return_value = {"access_token": "mocked"}
        get.return_value.json.return_value = {"id": 10}
        self.client.get(callback, {"state": state, "code": "example"})
        self.assertEqual(Member.objects.get().github_id, 10)
        self.assertEqual(self.client.get(callback, {"state": state, "code": "x"}).status_code, 400)
        get.return_value.json.return_value = [{"url": "https://example.org/profile"}]
        self.assertContains(self.post("preview"), "https://example.org/profile")
        self.assertEqual(get.call_args.args[0], "https://api.github.com/user/social_accounts")
        data = {"user": {"id": 9}, "base": {"repo": {"id": 123, "private": False}}, "merged_at": "today"}
        get.return_value.json.return_value = data
        with self.assertRaises(ValidationError):
            verify_pr(self.project, 10, self.data["proof_url"])
        data["user"]["id"] = 10
        self.client.post(self.url, self.data | {"channel": "email", "contact": "test@example.org"})
        self.post("send_code")
        code = re.search(r"Verification code: (\d{8})", mail.outbox[0].body)[1]
        self.post("confirm_code", code=code)
        reg = Registration.objects.get()
        self.assertTrue(reg.eligible)
        invite(self.owner, reg.pk, "Hi")
        self.assertEqual(mail.outbox[-1].to, ["test@example.org"])
