from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from .management.commands import run_sync_worker as worker
from .models import Project, SyncJob


class WorkerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="operator")
        self.repo = self.enterContext(patch.object(worker, "sync_project"))
        self.batch = self.enterContext(patch.object(worker, "sync_projects"))

    def job(self, mode="repo", query="demo/tool", **kwargs):
        return SyncJob.objects.create(user=self.user, mode=mode, query=query, **kwargs)

    def test_success_once_and_only_matching_sample_retired(self):
        sample = Project.objects.create(pk=-1, full_name="Demo/Tool", sample=True)
        other = Project.objects.create(pk=-2, full_name="other/tool", sample=True)
        self.repo.return_value = Project.objects.create(pk=11, full_name="demo/tool")
        job = self.job()
        self.assertTrue(worker.run_next())
        self.assertFalse(worker.run_next())
        self.repo.assert_called_once_with(job.query)
        job.refresh_from_db()
        self.assertEqual(job.status, "success")
        self.assertLessEqual(job.started_at, job.finished_at)
        self.assertSetEqual(set(Project.objects.filter(active=True)), {other, self.repo.return_value})
        self.assertTrue(Project.objects.filter(pk=sample.pk, active=False).exists())

    def test_batch_partial_and_failed_are_distinct(self):
        topic = self.job("topic", "python", limit=4, min_stars=50)
        refresh = self.job("refresh", "")
        self.batch.side_effect = [
            {"synced": 2, "candidates": 1, "errors": ["timeout"]},
            {"synced": 0, "candidates": 0, "errors": ["quota"]},
        ]
        worker.run_next()
        self.batch.assert_called_once_with(
            ["python"], limit=4, min_stars=50, refresh=False, readmes=True
        )
        worker.run_next()
        self.assertTrue(self.batch.call_args.kwargs["refresh"])
        for job, status, text in [(topic, "partial", "timeout"), (refresh, "failed", "quota")]:
            job.refresh_from_db()
            self.assertEqual(job.status, status)
            self.assertIn(text, job.result)

    def test_retry_requires_resubmission_and_unexpected_details_stay_out_of_result(self):
        self.repo.side_effect = [worker.SyncError("稍后重试"), RuntimeError("internal detail")]
        initial = self.job()
        worker.run_next()
        self.assertFalse(worker.run_next())
        retry = self.job()
        with self.assertLogs(level="ERROR"):
            worker.run_next()
        initial.refresh_from_db()
        retry.refresh_from_db()
        self.assertEqual((initial.status, initial.result), ("failed", "稍后重试"))
        self.assertEqual(retry.status, "failed")
        self.assertNotIn("internal detail", retry.result)

    def test_startup_expires_abandoned_jobs_only(self):
        old = self.job(status="running", started_at=timezone.now() - timedelta(hours=4))
        live = self.job(query="demo/live", status="running", started_at=timezone.now())
        call_command("run_sync_worker", "--once")
        old.refresh_from_db()
        live.refresh_from_db()
        self.assertEqual((old.status, live.status), ("failed", "running"))
        self.assertIsNotNone(old.finished_at)
        self.repo.assert_not_called()
