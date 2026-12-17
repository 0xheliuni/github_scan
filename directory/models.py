from datetime import timedelta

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
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="links")
    platform = models.CharField(max_length=48)
    kind = models.CharField(max_length=32)
    url = models.URLField(max_length=500)
    source_url = models.URLField(max_length=500)
    source_kind = models.CharField(max_length=32, default="readme")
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


class SyncJob(models.Model):
    MODES = {"repo": "指定仓库", "topic": "按主题发现", "refresh": "刷新现有项目"}
    STATES = {
        "queued": "排队中",
        "running": "同步中",
        "success": "已完成",
        "partial": "部分完成",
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

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["mode", "query"],
                condition=models.Q(status__in=["queued", "running"]),
                name="one_queued_job_per_query",
            )
        ]
