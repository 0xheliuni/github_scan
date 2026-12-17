import logging
import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from directory.models import Project, SyncJob
from directory.sync import SyncError, sync_project, sync_projects


def run_next():
    # Compare and set also works with SQLite, where SELECT FOR UPDATE is a no-op.
    job = SyncJob.objects.filter(status="queued").order_by("pk").first()
    if not job or not SyncJob.objects.filter(pk=job.pk, status="queued").update(
        status="running", started_at=timezone.now()
    ):
        return False
    status = "success"
    try:
        if job.mode == "repo":
            project = sync_project(job.query)
            result = f"{project.full_name} 同步完成，{project.links.filter(status='pending').count()} 个入口待审核"
        else:
            summary = sync_projects(
                [job.query] if job.mode == "topic" else [],
                limit=job.limit,
                min_stars=job.min_stars,
                refresh=job.mode == "refresh",
                readmes=True,
            )
            result = f"已同步 {summary['synced']} 个项目，新增 {summary['candidates']} 个候选入口"
            if summary["errors"]:
                status = "partial" if summary["synced"] else "failed"
                result += "；" + "；".join(summary["errors"][:3])
        # A public project manually added to the demo supersedes its illustrative row.
        for name in Project.objects.filter(sample=True, active=True).values_list("full_name", flat=True):
            if Project.objects.filter(sample=False, active=True, full_name__iexact=name).exists():
                Project.objects.filter(sample=True, full_name=name).update(active=False)
    except SyncError as exc:
        status, result = "failed", str(exc)
    except Exception:
        logging.getLogger(__name__).exception("Unexpected error in sync job %s", job.pk)
        status, result = "failed", "任务异常，请查看同步进程日志后重试。"
    SyncJob.objects.filter(pk=job.pk, status="running").update(
        status=status, result=result, finished_at=timezone.now()
    )
    return True


class Command(BaseCommand):
    help = "处理工作台提交的同步任务（部署一个实例）"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="只处理一项任务后退出")

    def handle(self, *args, **options):
        SyncJob.objects.filter(
            status="running", started_at__lt=timezone.now() - timedelta(hours=3)
        ).update(status="failed", result="任务中断，请重新提交", finished_at=timezone.now())
        while True:
            close_old_connections()
            worked = run_next()
            if options["once"]:
                return
            if not worked:
                time.sleep(2)
