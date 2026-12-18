import logging
import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from directory import planning, quota
from directory.models import Project, SyncJob
from directory.sync import SyncError, sync_project, sync_projects
from signups import delivery


def run_next():
    job = planning.next_job()
    if not job:
        return False
    status = "success"
    try:
        if job.plan_id:
            planning.run_slice(job)
            return True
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
            plan__isnull=True, status="running", started_at__lt=timezone.now() - timedelta(hours=3)
        ).update(status="failed", result="任务中断，请重新提交", finished_at=timezone.now())
        next_tick = next_cleanup = 0
        while True:
            close_old_connections()
            if time.monotonic() >= next_tick:
                quota.heartbeat()
                planning.tick()
                next_tick = time.monotonic() + 15
            if time.monotonic() >= next_cleanup:
                delivery.cleanup()
                next_cleanup = time.monotonic() + 300
            if delivery.send_next() and options["once"]:
                return
            worked = run_next()
            if options["once"]:
                return
            if not worked:
                time.sleep(2)
