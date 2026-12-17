from django.core.management.base import BaseCommand, CommandError

from directory.sync import SyncError, sync_project, sync_projects


class Command(BaseCommand):
    help = "按主题发现热门项目、同步指定公开项目，或刷新已跟踪项目。"

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--topic", action="append", help="主题，可重复；默认 developer-tools 和 machine-learning"
        )
        mode.add_argument("--repo", metavar="OWNER/REPO", help="同步单个 GitHub 公开仓库")
        mode.add_argument("--refresh", action="store_true", help="只更新已跟踪项目的指标和快照")
        parser.add_argument("--readmes", action="store_true", help="刷新已有项目时也复查 README")
        parser.add_argument(
            "--limit", type=int, default=100, help="新一轮发现的项目数量上限（默认 100）"
        )
        parser.add_argument("--min-stars", type=int, default=1000, help="Stars 下限（默认 1000）")
        parser.add_argument("--days", type=int, default=90, help="近多少天有推送（默认 90）")

    def handle(self, *args, **options):
        try:
            if options["repo"]:
                project = sync_project(options["repo"])
                return f"已同步 {project.full_name}（{project.stars} Stars）。"
            summary = sync_projects(
                options["topic"],
                limit=options["limit"],
                min_stars=options["min_stars"],
                days=options["days"],
                refresh=options["refresh"],
                readmes=options["readmes"],
            )
        except SyncError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"已采样 {summary['synced']} 个项目，新增 {summary['candidates']} 条待审入口。"
        )
        if errors := summary["errors"]:
            for message in errors:
                self.stderr.write(message)
            raise CommandError(f"{len(errors)} 个项目出现同步错误，请检查后再试。")
