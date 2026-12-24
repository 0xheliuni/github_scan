"""Offline illustrative catalog; never sync rows flagged as sample projects."""

from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from directory.models import Bookmark, CommunityLink, Project, Snapshot
from signups.activity import record
from signups.models import Campaign, Member, Registration

# Names designate public projects. All metrics, review results and signups are fixtures.
SAMPLES = [
    (
        "vercel/next.js",
        "React 全栈应用开发框架",
        "TypeScript",
        137246,
        1248,
        "react",
        "discussions discord",
    ),
    (
        "supabase/supabase",
        "开源后端平台，提供数据库、认证和实时服务",
        "TypeScript",
        99362,
        967,
        "database",
        "discord discussions",
    ),
    (
        "fastapi/fastapi",
        "基于 Python 类型注解构建高性能 API",
        "Python",
        96842,
        489,
        "api",
        "discussions",
    ),
    (
        "microsoft/playwright",
        "面向现代 Web 应用的跨浏览器端到端测试",
        "TypeScript",
        79413,
        823,
        "testing",
        "discord",
    ),
    (
        "vitejs/vite",
        "下一代前端开发与构建工具",
        "TypeScript",
        77690,
        351,
        "frontend",
        "discord discussions",
    ),
    ("django/django", "适合快速开发的 Python Web 框架", "Python", 86540, 276, "web", "forum"),
    (
        "astral-sh/ruff",
        "用 Rust 编写的 Python 代码检查和格式化工具",
        "Rust",
        48960,
        542,
        "linter",
        "discussions",
    ),
    ("denoland/deno", "JavaScript 和 TypeScript 运行时", "Rust", 108960, 632, "runtime", "discord"),
    (
        "vuejs/core",
        "渐进式 JavaScript 框架",
        "TypeScript",
        55152,
        318,
        "frontend",
        "discussions discord",
    ),
    ("pallets/flask", "轻量级 Python Web 应用框架", "Python", 71116, 99, "web", "discussions"),
    ("golang/go", "Go 编程语言及核心工具链", "Go", 131427, 728, "language", "forum"),
    ("encode/httpx", "支持同步和异步请求的 Python HTTP 客户端", "Python", 15624, 193, "api", ""),
]
COMMUNITIES = {
    "vercel/next.js": "https://nextjs.org/discord",
    "supabase/supabase": "https://discord.supabase.com",
    "microsoft/playwright": "https://aka.ms/playwright/discord",
    "vitejs/vite": "https://chat.vite.dev",
    "django/django": "https://forum.djangoproject.com",
    "denoland/deno": "https://discord.gg/deno",
    "vuejs/core": "https://chat.vuejs.org",
    "golang/go": "https://forum.golangbridge.org",
}


class Command(BaseCommand):
    help = "在独立演示库中初始化示例数据；重复执行不覆盖已有操作"

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEMO_MODE:
            raise CommandError("请先设置 DEMO_MODE=1。")
        user, created = get_user_model().objects.get_or_create(username="local-demo")
        if created:
            user.set_unusable_password()
            user.save()
        now = timezone.now()
        projects = []
        for i, (name, desc, lang, stars, gain, topic, platforms) in enumerate(SAMPLES, start=1):
            project, created = Project.objects.get_or_create(
                pk=90000000000 + i,
                defaults={
                    "full_name": name,
                    "description": desc,
                    "language": lang,
                    "stars": stars,
                    "topics": [topic, "developer-tools"],
                    "forks": stars // (i + 3),
                    "synced_at": now,
                    "pushed_at": now - timedelta(hours=i * 3),
                    "sample": True,
                },
            )
            projects.append(project)
            if not created:
                continue
            if i in (1, 3, 5):
                Bookmark.objects.create(project=project, user=user)
            steps = [0, 4, 7, 12, 13, 19, 24, 31, 34, 46, 47, 50, 55, 61, 67, 68, 70, 80, 100]
            for n in range(8):
                offset = (3 * i) % 11
                ratio = (steps[offset + n] - steps[offset]) / (steps[offset + 7] - steps[offset])
                Snapshot.objects.create(
                    project=project,
                    day=now.date() - timedelta(days=7 - n),
                    stars=stars - gain + round(gain * ratio),
                    forks=project.forks,
                )
            for j, platform in enumerate(platforms.split()):
                pending = (i, j) in {(1, 1), (4, 0), (7, 0), (9, 1)}
                CommunityLink.objects.create(
                    project=project,
                    platform=platform,
                    kind="community" if platform == "discord" else "forum",
                    url=project.github + "/discussions"
                    if platform == "discussions"
                    else COMMUNITIES[name],
                    source_url=project.github + "#readme",
                    source_kind="demo",
                    purpose="技术交流",
                    status="pending" if pending else "approved",
                    checked_at=None if pending else now,
                )
        campaign, created = Campaign.objects.get_or_create(
            slug="devtools",
            defaults={
                "title": "开发工具 · 英文访谈",
                "owner": user,
                "purpose": "A 20-minute conversation in English about your experience building and using open-source developer tools.",
                "ends_at": now + timedelta(days=30),
            },
        )
        if created:
            campaign.projects.set(projects[:5])
            for n, region in enumerate(("CA", "US", "GB")):
                reg = Registration.objects.create(
                    campaign=campaign,
                    member=Member.objects.create(github_id=-10 - n),
                    project=projects[n],
                    region=region,
                    verified_at=now,
                    confirmed_at=now,
                    proof_url=projects[n].github + "/pull/1",
                    expires_at=campaign.ends_at,
                )
                record(reg, "registered")
                record(reg, "confirmed", "system")
        self.stdout.write("演示库已就绪。")
