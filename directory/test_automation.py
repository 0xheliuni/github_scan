from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from . import evidence, planning, quota
from .management.commands.run_sync_worker import run_next
from .models import (
    ApiWindow,
    CommunityLink,
    GitHubAccess,
    Project,
    SyncJob,
    SyncPlan,
    Workspace,
)
from .regions import location_label
from .sync import _GitHub, sync_project
from .test_sync import readme, reply, repo


@override_settings(DEMO_MODE=False)
class AutomationTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create(username="admin", is_staff=True, is_superuser=True)
        self.client.force_login(self.admin)
        self.get = self.enterContext(patch("requests.Session.get"))
        self.enterContext(patch.dict("os.environ", {"GITHUB_TOKEN": "", "GITHUB_PUBLIC_TOKEN": ""}))
        self.plan = SyncPlan.objects.create(owner=self.admin, name="开源工具", query="python")
        self.link = f"/sync/plans/{self.plan.pk}/action/"

    def drain(self):
        for _ in range(30):
            if not run_next():
                return
        self.fail("Worker did not become idle")

    def test_views_and_plan_permissions(self):
        for path in [
            "/settings/",
            "/sync/plans/",
            "/sync/plans/new/",
            "/reviews/rules/",
            "/messages/",
            "/messages/accounts/",
            "/messages/templates/",
        ]:
            self.assertEqual(self.client.get(path).status_code, 200, path)
        data = dict(
            name="每日计划",
            mode="topic",
            query="python",
            limit=25,
            days=30,
            min_stars=0,
            daily_limit=10,
            at="09:00",
            cadence="daily",
            interval=60,
            zone="Asia/Shanghai",
        )
        self.client.post("/sync/plans/new/", data | {"cadence": "interval", "interval": 0})
        self.client.post("/sync/plans/new/", data | {"zone": "Mars"})
        self.client.post("/sync/plans/new/", data | {"keywords": "stars:>10"})
        self.assertEqual(SyncPlan.objects.count(), 1)
        self.assertRedirects(self.client.post("/sync/plans/new/", data), "/sync/plans/")
        self.assertFalse(SyncPlan.objects.last().enabled)
        self.client.post(self.link, {"action": "enable"})
        self.plan.refresh_from_db()
        self.assertEqual(self.plan.next_run.hour, 1)
        self.client.force_login(User.objects.create(username="other", is_staff=True))
        self.assertEqual(self.client.post(self.link, {"action": "pause"}).status_code, 404)
        self.assertEqual(self.client.post("/settings/", {"action": "delivery"}).status_code, 403)
        self.assertEqual(self.client.post("/reviews/rules/", {"action": "enable"}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get("/settings/").status_code, 302)

    def test_schedule_catchup_and_exclusion(self):
        self.plan.enabled = True
        self.plan.cadence = "interval"
        self.plan.next_run = timezone.now() - timedelta(days=2)
        self.plan.save()
        planning.tick()
        planning.tick()
        self.assertFalse(planning.enqueue(self.plan.pk))
        self.assertEqual(SyncJob.objects.count(), 1)
        self.plan.refresh_from_db()
        self.assertGreater(self.plan.next_run, timezone.now())
        self.assertEqual(planning.due_after(self.plan, datetime(2026, 2, 18, tzinfo=UTC)).hour, 6)
        self.client.post(self.link, {"action": "cancel"})
        self.assertFalse(run_next())
        self.get.assert_not_called()

    def test_shared_quota_resume_from_readme(self):
        planning.enqueue(self.plan.pk)
        self.get.side_effect = [
            reply({"items": [repo()]}),
            reply(repo()),
            reply(status=429, **{"Retry-After": "120"}),
            readme("[Forum](https://discord.gg/test)"),
        ]
        self.drain()
        job = SyncJob.objects.get()
        self.assertEqual(job.status, "waiting")
        self.assertEqual(job.progress["readme"], 1)
        self.assertIsNone(SyncPlan.objects.get().through)
        self.assertGreater(job.resume_at, timezone.now() + timedelta(seconds=110))
        ApiWindow.objects.all().update(blocked_until=timezone.now())
        SyncJob.objects.update(resume_at=timezone.now())
        self.drain()
        job.refresh_from_db()
        self.assertEqual(
            (job.status, job.progress["added"], job.progress["core"], job.progress["search"]),
            ("success", 1, 3, 1),
        )
        self.assertEqual(self.get.call_count, 4)
        self.assertTrue(SyncPlan.objects.get().through)
        self.assertEqual(CommunityLink.objects.get().excerpt, "Forum")
        self.assertContains(self.client.get("/sync/"), "Core 3 / Search 1")

    def test_incomplete_results_do_not_advance(self):
        self.get.return_value = reply({"items": [], "incomplete_results": True})
        planning.enqueue(self.plan.pk)
        self.drain()
        self.assertIsNone(SyncPlan.objects.get().through)
        self.assertEqual(SyncJob.objects.get().status, "failed")

    def test_day_limit_and_cursor(self):
        self.plan.daily_limit = 1
        self.plan.save()
        two = repo(2, "org/two")
        self.get.side_effect = [
            reply({"items": [repo(), two]}),
            reply(repo()),
            reply(status=404),
            reply(two),
            reply(status=404),
            reply({"items": [repo(), two]}),
        ]
        for _ in range(2):
            planning.enqueue(self.plan.pk)
            self.drain()
        self.assertEqual(Project.objects.count(), 1)
        self.assertEqual(self.get.call_count, 3)
        self.assertIsNone(SyncPlan.objects.get().through)
        SyncPlan.objects.update(count_day=None)
        planning.enqueue(self.plan.pk)
        self.drain()
        self.assertEqual(Project.objects.count(), 2)
        self.assertTrue(SyncPlan.objects.get().through)
        planning.enqueue(self.plan.pk)
        self.drain()
        self.assertEqual(self.get.call_count, 6)
        self.assertEqual(SyncJob.objects.last().progress["skipped"], 2)
        self.assertEqual(self.client.get("/?sort=new").context["rows"].paginator.count, 2)

    def test_retry_failed_readme_before_new_candidates(self):
        self.get.side_effect = [
            reply({"items": [repo()]}),
            reply(repo()),
            reply({"encoding": "none"}),
            readme("[Group](https://discord.gg/demo)"),
        ]
        planning.enqueue(self.plan.pk)
        self.drain()
        self.assertEqual(SyncJob.objects.last().status, "partial")
        self.assertFalse(SyncPlan.objects.get().through)
        planning.enqueue(self.plan.pk)
        self.drain()
        self.assertEqual(self.get.call_count, 4)
        self.assertEqual(SyncJob.objects.last().status, "success")
        self.assertEqual(CommunityLink.objects.count(), 1)

    def test_split_large_window(self):
        self.get.side_effect = [
            reply({"items": [], "total_count": 1500}),
            reply({"items": []}),
            reply({"items": []}),
        ]
        planning.enqueue(self.plan.pk)
        self.drain()
        self.assertEqual(self.get.call_count, 3)
        self.assertNotEqual(
            self.get.call_args_list[1].kwargs["params"]["q"],
            self.get.call_args_list[2].kwargs["params"]["q"],
        )
        self.assertTrue(SyncPlan.objects.get().through)

    def test_disappeared_search_hit_does_not_block_future_windows(self):
        two = repo(2, "org/two")
        self.get.side_effect = [
            reply({"items": [repo(), two]}),
            reply(status=404),
            reply(two),
            readme("Project"),
            reply({"items": []}),
        ]
        planning.enqueue(self.plan.pk)
        self.drain()
        job = SyncJob.objects.get()
        self.assertEqual(job.status, "partial")
        self.assertIn("本窗口不再重试", job.result)
        self.assertTrue(SyncPlan.objects.get().through)
        self.assertEqual(Project.objects.get().pk, 2)
        planning.enqueue(self.plan.pk)
        self.drain()
        self.assertTrue(self.get.call_args.args[0].endswith("/search/repositories"))
        self.assertEqual(SyncJob.objects.last().status, "success")

    def test_permanently_invalid_readme_cannot_pin_cursor(self):
        self.get.side_effect = [reply({"items": [repo()]}), reply(repo())] + [
            reply({"encoding": "none"})
        ] * 3
        for _ in range(3):
            planning.enqueue(self.plan.pk)
            self.drain()
        plan = SyncPlan.objects.get()
        self.assertEqual(self.get.call_count, 5)
        self.assertTrue(plan.through)
        self.assertEqual(plan.cursor, {})
        self.assertIn("本窗口不再重试", SyncJob.objects.last().result)
        self.assertFalse(Project.objects.get().sources_at)

    def test_long_pause_rechecks_visibility_before_readme(self):
        self.get.side_effect = [
            reply({"items": [repo()]}),
            reply(repo()),
            reply(status=429),
            reply(repo(private=True)),
        ]
        planning.enqueue(self.plan.pk)
        self.drain()
        self.assertEqual(SyncJob.objects.get().status, "waiting")
        Project.objects.update(synced_at=timezone.now() - timedelta(hours=1))
        ApiWindow.objects.update(blocked_until=timezone.now())
        SyncJob.objects.update(resume_at=timezone.now())
        self.drain()
        self.assertFalse(Project.objects.get().active)
        self.assertTrue(self.get.call_args.args[0].endswith("/repos/demo/project"))
        self.assertFalse(CommunityLink.objects.exists())
        self.assertTrue(SyncPlan.objects.get().through)

    def test_reserve_keeps_interactive_capacity(self):
        end = timezone.now() + timedelta(minutes=7)
        ApiWindow.objects.create(bucket="ip:search", capacity=10, remaining=2, resets_at=end)
        planning.enqueue(self.plan.pk)
        self.drain()
        self.get.assert_not_called()
        self.assertEqual(SyncJob.objects.get().status, "waiting")
        quota.guard(False, "search", 0)
        with self.assertRaises(quota.PauseSync) as ctx:
            quota.observe(False, "core", reply(status=403))
        self.assertIsNone(ctx.exception.until)

    def test_credentials_encrypted_no_echo_and_probe(self):
        token = "synthetic-public-only-token"
        r = self.client.post(
            "/settings/", {"action": "set", "role": "web", "token": token}, secure=True, follow=True
        )
        self.assertNotContains(r, token)
        self.assertNotIn(token, GitHubAccess.objects.get(pk="web").encrypted)
        with _GitHub() as client:
            self.assertNotIn("Authorization", client.headers)
        window = {"limit": 5000, "remaining": 4432, "reset": int(timezone.now().timestamp() + 600)}
        self.get.return_value = reply({"resources": {"core": window, "search": window}})
        r = self.client.post("/settings/", {"action": "test", "role": "web"}, follow=True)
        self.assertContains(r, "4432 / 5000")
        self.assertNotContains(r, token)

    def test_rule_preview_and_rollback_respect_manual(self):
        self.get.side_effect = [
            reply(repo(has_discussions=True)),
            readme("Join our [Discord](https://discord.gg/demo) server."),
            reply(repo(has_discussions=False)),
            reply(status=304),
        ]
        sync_project("demo/project")
        self.assertEqual(evidence.preview().count(), 1)
        self.assertContains(self.client.get("/reviews/"), "Join our")
        self.client.post("/reviews/rules/", {"action": "enable"})
        self.assertEqual(evidence.apply_rule(), 1)
        self.assertTrue(CommunityLink.objects.get(platform="discussions").automatic)
        self.assertEqual(CommunityLink.objects.get(platform="discord").status, "pending")
        self.assertEqual(evidence.apply_rule(undo=True), 1)
        self.assertFalse(Workspace.current().auto_review)
        link = CommunityLink.objects.get(platform="discussions")
        self.client.post(
            f"/reviews/{link.pk}/",
            {"status": "approved", "version": link.updated_at.isoformat(), "purpose": "支持"},
        )
        self.assertEqual(evidence.apply_rule(undo=True), 0)
        sync_project("demo/project")
        link.refresh_from_db()
        self.assertTrue(link.missing)
        self.assertEqual(link.state, "stale")

    def test_only_explicit_regions(self):
        self.assertEqual(location_label("Toronto, Canada"), "加拿大")
        for place in ["London", "US / Canada", "Remote", "Tokyo", "Canada, Germany", ""]:
            self.assertEqual(location_label(place), "")

    def test_manual_team_inbox_only_on_project_domain(self):
        project = Project.objects.create(
            pk=199, full_name="demo/project", homepage="https://example.org"
        )
        form = {
            "url": "partners@example.org",
            "platform": "team_email",
            "kind": "form",
            "source_url": "https://example.org/work",
            "project_channel": "on",
            "purpose": "团队合作",
        }
        for extra in [
            {"url": "person@example.org"},
            {"url": "support@example.org"},
            {"url": "hello@other.org", "source_url": "https://other.org"},
        ]:
            self.client.post("/projects/199/links/", form | extra)
        self.assertFalse(project.links.exists())
        self.client.post("/projects/199/links/", form)
        self.assertEqual(project.links.get().team_email, "partners@example.org")
        self.assertEqual(project.links.get().state, "pending")
        self.assertNotIn(b"partners@", self.client.get("/projects.csv").content)

    def test_refresh_skips_today_and_sources_expire(self):
        Project.objects.create(
            pk=1, full_name="demo/project", sources_at=timezone.now(), synced_at=timezone.now()
        )
        self.plan.mode = "refresh"
        self.plan.save()
        planning.enqueue(self.plan.pk)
        self.drain()
        self.plan.mode = "sources"
        self.plan.save()
        planning.enqueue(self.plan.pk)
        self.drain()
        self.get.assert_not_called()
        Project.objects.filter(pk=1).update(sources_at=timezone.now() - timedelta(days=8))
        self.get.side_effect = [reply(repo()), readme("Join our [server](https://discord.gg/ABC).")]
        planning.enqueue(self.plan.pk)
        self.drain()
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(CommunityLink.objects.get().excerpt, "Join our server .")
