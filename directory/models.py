from datetime import time, timedelta

from django.db import models
from django.utils import timezone


class Project(models.Model):
    id = models.BigIntegerField(primary_key=True)
    full_name = models.CharField(max_length=220, db_index=True)
    description = models.TextField(blank=True)
    language = models.CharField(max_length=80, blank=True)
    topics = models.JSONField(default=list, blank=True)
    stars = models.PositiveBigIntegerField(default=0)
    forks = models.PositiveBigIntegerField(default=0)
    pushed_at = models.DateTimeField(null=True)
    active = models.BooleanField(default=True)
    homepage = models.URLField(max_length=500, blank=True)
    synced_at = models.DateTimeField(null=True)
    readme_etag = models.CharField(max_length=250, blank=True)
    readme_sha = models.CharField(max_length=100, blank=True)
    sample = models.BooleanField(default=False)
    discovered_at = models.DateTimeField(null=True, db_index=True)
    sources_at = models.DateTimeField(null=True)
    discussions = models.BooleanField(null=True)

    @property
    def github(self):
        return f"https://github.com/{self.full_name}"

    def __str__(self):
        return self.full_name


class Snapshot(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="snapshots")
    day = models.DateField()
    stars = models.PositiveBigIntegerField()
    forks = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "day"], name="daily_snapshot")]


PLATFORMS = {
    "discord": "Discord",
    "discussions": "Discussions",
    "slack": "Slack",
    "matrix": "Matrix",
    "telegram": "Telegram",
    "discourse": "Discourse",
    "zulip": "Zulip",
    "reddit": "Reddit",
    "linkedin": "LinkedIn",
    "x": "X",
    "instagram": "Instagram",
    "mastodon": "Mastodon",
    "bluesky": "Bluesky",
    "calendly": "Calendly",
    "cal": "Cal.com",
    "youtube": "YouTube",
    "website": "项目官网",
    "forum": "社区论坛",
    "irc": "IRC",
    "threads": "Threads",
    "facebook": "Facebook",
    "whatsapp": "WhatsApp Business",
    "devto": "DEV Community",
    "other": "其他渠道",
    "team_email": "团队合作邮箱",
}
KINDS = {
    "community": "社区邀请",
    "forum": "论坛讨论",
    "form": "合作表单",
    "booking": "预约页面",
    "social_profile": "项目主页",
}
STATES = {"pending": "待审核", "approved": "已核验", "rejected": "已驳回", "stale": "待复核"}


class CommunityLink(models.Model):
    team_email = models.EmailField(blank=True)
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="links")
    platform = models.CharField(max_length=48)
    kind = models.CharField(max_length=32)
    url = models.URLField(max_length=500)
    source_url = models.URLField(max_length=500)
    source_kind = models.CharField(max_length=32, default="readme")
    excerpt = models.CharField(max_length=350, blank=True)
    previous_excerpt = models.CharField(max_length=350, blank=True)
    evidence_at = models.DateTimeField(null=True)
    source_sha = models.CharField(max_length=64, blank=True)
    missing = models.BooleanField(default=False)
    automatic = models.BooleanField(default=False)
    purpose = models.CharField(max_length=160, blank=True)
    status = models.CharField(max_length=16, choices=STATES, default="pending")
    checked_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    reviewer = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "url"], name="project_link")]

    @property
    def label(self):
        return PLATFORMS.get(self.platform, self.platform)

    @property
    def state(self):
        if self.status == "approved" and (
            not self.checked_at or self.checked_at <= timezone.now() - timedelta(days=30)
        ):
            return "stale"
        return self.status

    @property
    def state_label(self):
        return STATES[self.state]

    @property
    def kind_label(self):
        return KINDS.get(self.kind, self.kind)


class Bookmark(models.Model):
    user = models.ForeignKey("auth.User", on_delete=models.CASCADE)
    project = models.ForeignKey(Project, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "project"], name="project_bookmark")]


class ReviewLog(models.Model):
    link = models.ForeignKey(CommunityLink, on_delete=models.CASCADE)
    reviewer = models.ForeignKey("auth.User", null=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=16, choices=STATES)
    purpose = models.CharField(max_length=160, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    rule = models.CharField(max_length=48, blank=True)
    source_sha = models.CharField(max_length=64, blank=True)


class Workspace(models.Model):
    reserve = models.PositiveSmallIntegerField(default=20)
    pool_limit = models.PositiveIntegerField(default=1000)
    auto_review = models.BooleanField(default=False)
    translate = models.BooleanField(default=True)
    pause_delivery = models.BooleanField(default=False)
    confirmations = models.BooleanField(default=False)
    heartbeat = models.DateTimeField(null=True)

    @classmethod
    def current(cls):
        return cls.objects.get_or_create(pk=1)[0]


class GitHubAccess(models.Model):
    role = models.CharField(primary_key=True, max_length=8)
    encrypted = models.TextField(blank=True)
    environment_set = models.BooleanField(null=True)
    checked_at = models.DateTimeField(null=True)
    result = models.CharField(max_length=180, blank=True)
    probe = models.BooleanField(default=False)


class ApiWindow(models.Model):
    # Anonymous users normally share one public egress. Budget authenticated traffic
    # together too, so two tokens for one account never double the available balance.
    bucket = models.CharField(max_length=20, primary_key=True)
    remaining = models.PositiveIntegerField(null=True)
    capacity = models.PositiveIntegerField(null=True)
    resets_at = models.DateTimeField(null=True)
    blocked_until = models.DateTimeField(null=True)
    updated_at = models.DateTimeField(auto_now=True)


class SyncPlan(models.Model):
    MODES = {"topic": "发现新项目", "refresh": "更新项目指标", "sources": "复查社区来源"}
    owner = models.ForeignKey("auth.User", on_delete=models.PROTECT)
    name = models.CharField(max_length=64)
    mode = models.CharField(max_length=16, choices=MODES, default="topic")
    query = models.CharField(max_length=50, blank=True)
    keywords = models.CharField(max_length=64, blank=True)
    language = models.CharField(max_length=35, blank=True)
    min_stars = models.PositiveIntegerField(default=1000)
    days = models.PositiveSmallIntegerField(default=90)
    limit = models.PositiveSmallIntegerField(default=100)
    daily_limit = models.PositiveSmallIntegerField(default=20)
    readmes = models.BooleanField(default=True)
    cadence = models.CharField(
        max_length=12, choices={"daily": "每天定时", "interval": "间隔循环"}, default="daily"
    )
    interval = models.PositiveSmallIntegerField(default=360)
    at = models.TimeField(default=time(9))
    zone = models.CharField(max_length=64, default="Asia/Shanghai")
    enabled = models.BooleanField(default=False)
    next_run = models.DateTimeField(null=True, db_index=True)
    last_run = models.DateTimeField(null=True)
    through = models.DateTimeField(null=True)
    cursor = models.JSONField(default=dict, blank=True)
    count_day = models.DateField(null=True)
    day_count = models.PositiveIntegerField(default=0)

    @property
    def frequency(self):
        if self.cadence == "interval":
            return f"每 {self.interval} 分钟"
        return f"每天 {self.at:%H:%M}"


class SyncJob(models.Model):
    MODES = {
        "repo": "指定仓库",
        "topic": "按主题发现",
        "refresh": "刷新现有项目",
        "sources": "复查社区来源",
    }
    STATES = {
        "queued": "排队中",
        "running": "同步中",
        "success": "已完成",
        "partial": "部分完成",
        "waiting": "等待恢复",
        "cancelled": "已取消",
        "failed": "失败",
    }
    user = models.ForeignKey("auth.User", on_delete=models.PROTECT)
    mode = models.CharField(max_length=16, choices=MODES)
    query = models.CharField(max_length=220, blank=True)
    limit = models.PositiveSmallIntegerField(default=10)
    min_stars = models.PositiveIntegerField(default=1000)
    status = models.CharField(max_length=16, default="queued", choices=STATES)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True)
    finished_at = models.DateTimeField(null=True)
    result = models.TextField(blank=True)
    plan = models.ForeignKey(SyncPlan, on_delete=models.PROTECT, null=True, related_name="jobs")
    scheduled_at = models.DateTimeField(null=True)
    resume_at = models.DateTimeField(null=True)
    progress = models.JSONField(default=dict, blank=True)
    touched_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["mode", "query"],
                condition=models.Q(status__in=["queued", "running"], plan__isnull=True),
                name="one_queued_job_per_query",
            ),
            models.UniqueConstraint(fields=["plan", "scheduled_at"], name="one_plan_tick"),
            models.UniqueConstraint(
                fields=["plan"],
                condition=models.Q(status__in=["queued", "running", "waiting"]),
                name="one_live_plan_job",
            ),
        ]
