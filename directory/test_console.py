"""Operator-facing route tests using only synthetic records and the Django test DB."""

import csv
from datetime import timedelta
from io import StringIO

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from signups.models import Campaign, Invitation, Member, Registration

from .models import Bookmark, CommunityLink, Project, ReviewLog, Snapshot, SyncJob


@override_settings(DEMO_MODE=False)
class ConsoleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.operator = User.objects.create(username="staff", is_staff=True)
        cls.other = User.objects.create(username="second", is_staff=True)
        cls.project = Project.objects.create(pk=1, full_name="demo/atlas", language="Python", stars=80)

    def setUp(self):
        self.client.force_login(self.operator)

    def link(self, url, **fields):
        values = dict(
            platform="forum",
            kind="forum",
            source_url=self.project.github,
            checked_at=timezone.now(),
            status="approved",
            purpose="协作",
        )
        return self.project.links.create(url=url, **(values | fields))

    def test_staff_only_and_inactive_projects(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("projects")).status_code, 302)
        self.client.force_login(User.objects.create(username="visitor"))
        self.assertEqual(self.client.get(reverse("export_csv")).status_code, 403)
        self.assertEqual(self.client.post(reverse("jobs"), {"mode": "refresh"}).status_code, 403)
        self.assertFalse(SyncJob.objects.exists())
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(reverse("project", args=[1])).status_code, 200)
        Project.objects.filter(pk=1).update(active=False)
        self.assertEqual(self.client.get(reverse("project", args=[1])).status_code, 404)

    def test_growth_requires_exact_seven_day_baseline_and_preserves_decreases(self):
        today = timezone.now().date()
        for pk, age in [(1, 7), (2, 8)]:
            if pk == 2:
                Project.objects.create(pk=pk, full_name="demo/recent", stars=80)
            Snapshot.objects.create(project_id=pk, day=today, stars=80)
            Snapshot.objects.create(project_id=pk, day=today - timedelta(days=age), stars=84)
        response = self.client.get(reverse("projects"), {"sort": "growth"})
        self.assertEqual([(p.pk, p.growth) for p in response.context["rows"]], [(1, -4)])

    def test_export_only_approved_public_forums_and_escape_formulas(self):
        forum = self.link("https://community.example.org/forum", purpose="=1+1")
        self.link("https://discord.gg/private", kind="community", platform="discord")
        self.link("https://example.org/stale", checked_at=timezone.now() - timedelta(days=31))
        self.link("https://example.org/draft", status="pending")
        self.link("https://example.org/forum?token=restricted")
        Project.objects.create(pk=2, full_name="demo/other", language="Go")
        response = self.client.get(reverse("export_csv"), {"language": "Python"})
        rows = list(csv.reader(StringIO(response.content.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 2)
        self.assertIn(forum.url, rows[1])
        self.assertIn("'=1+1", rows[1])

    def test_expired_reviews_excluded_from_platform_filters(self):
        expired = self.link("https://demo.example.org", checked_at=timezone.now() - timedelta(days=31))
        rows = self.client.get(reverse("reviews")).context["rows"]
        self.assertEqual(list(rows), [expired])
        response = self.client.get(reverse("projects"), {"platform": "forum"})
        self.assertEqual(list(response.context["rows"]), [])
        self.assertEqual((response.context["approved_count"], response.context["pending"]), (0, 1))

    def test_review_conflict_leaves_newer_decision_and_log_intact(self):
        link = self.link("https://demo.example.org", status="pending", checked_at=None)
        url = reverse("review", args=[link.pk])
        decision = {"version": link.updated_at.isoformat(), "status": "approved", "purpose": "社区协作"}
        self.client.post(url, decision)
        self.client.force_login(self.other)
        self.client.post(url, {**decision, "status": "rejected"})
        link.refresh_from_db()
        self.assertEqual((link.state, link.reviewer), ("approved", self.operator))
        self.assertEqual(ReviewLog.objects.get().reviewer, self.operator)

    def test_bookmarks_are_idempotent_and_private_to_operator(self):
        url = reverse("bookmark", args=[1])
        self.assertEqual(self.client.get(url).status_code, 405)
        for _ in range(2):
            self.client.post(url, {"save": "1"})
        self.assertEqual(Bookmark.objects.get().user, self.operator)
        self.client.force_login(self.other)
        self.assertEqual(list(self.client.get(reverse("projects"), {"saved": "1"}).context["rows"]), [])
        self.client.post(url, {"save": "0"})
        self.assertEqual(Bookmark.objects.count(), 1)
        self.client.force_login(self.operator)
        self.client.post(url, {"save": "0"})
        self.assertFalse(Bookmark.objects.exists())

    def test_manual_entry_requires_project_confirmation_and_review(self):
        endpoint = reverse("add_link", args=[1])
        data = {
            "url": "https://community.example.org",
            "source_url": self.project.github,
            "purpose": "开源协作",
            "platform": "forum",
            "kind": "forum",
            "project_channel": "on",
        }
        for invalid in [
            {"url": "http://example.org"},
            {"url": "https://discord.com/users/123"},
            {"project_channel": ""},
            {"source_url": "https://user@example.org"},
        ]:
            self.client.post(endpoint, data | invalid)
        self.assertFalse(CommunityLink.objects.exists())
        for _ in range(2):
            self.client.post(endpoint, data)
        link = CommunityLink.objects.get()
        self.assertEqual(
            (link.project, link.status, link.source_kind), (self.project, "pending", "manual")
        )

    def test_sync_request_validation_normalization_and_queue_deduplication(self):
        endpoint = reverse("jobs")
        for invalid in [
            {"mode": "repo", "query": "demo/atlas/readme"},
            {"mode": "topic", "query": "topic:python"},
            {"mode": "refresh", "limit": 101},
        ]:
            self.client.post(endpoint, invalid)
        self.assertFalse(SyncJob.objects.exists())
        for query in ["https://github.com/Demo/Atlas/", "demo/atlas"]:
            self.client.post(endpoint, {"mode": "repo", "query": query})
        job = SyncJob.objects.get()
        self.assertEqual((job.user, job.query, job.status), (self.operator, "demo/atlas", "queued"))

    def test_campaign_filters_and_invite_ownership(self):
        self.client.post(
            reverse("campaigns"),
            {
                "title": "Developer interview",
                "purpose": "Feedback",
                "projects": [1],
                "days": 7,
            },
        )
        campaign = Campaign.objects.get()
        now = timezone.now()
        for n, region in enumerate(["CA", "GB", "CA"], 1):
            Registration.objects.create(
                member=Member.objects.create(github_id=n),
                project=self.project,
                campaign=campaign,
                region=region,
                expires_at=campaign.ends_at,
                verified_at=now,
                confirmed_at=now,
                revoked_at=now if n == 3 else None,
            )
        eligible = Registration.objects.get(member__github_id=1)
        url = reverse("campaign", args=[campaign.pk])
        self.assertEqual(list(self.client.get(url, {"region": "CA"}).context["rows"]), [eligible])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(
            self.client.post(reverse("invite", args=[eligible.pk]), {"message": "Hi"}).status_code, 404
        )
        self.assertFalse(Invitation.objects.exists())
        self.client.force_login(self.operator)
        self.client.post(url, {"close": "1"})
        self.assertFalse(Registration.objects.eligible().exists())
