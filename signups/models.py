from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone

from directory.models import PLATFORMS


class Campaign(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    title = models.CharField(max_length=180)
    slug = models.SlugField(max_length=100, unique=True)
    purpose = models.TextField()
    projects = models.ManyToManyField("directory.Project", related_name="campaigns")
    ends_at = models.DateTimeField()
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("signups:join", args=[self.slug])

    @property
    def is_open(self):
        return self.active and self.ends_at > timezone.now() and self.owner.is_active

    def clean(self):
        if self.pk and self.registrations.exists():
            original = Campaign.objects.get(pk=self.pk)
            if (self.owner_id, self.purpose) != (original.owner_id, original.purpose):
                raise ValidationError("已有报名，修改活动负责人或用途请新建活动。")


class Member(models.Model):
    github_id = models.BigIntegerField(unique=True)
    do_not_contact = models.BooleanField(default=False)


SOCIAL_CHANNELS = [
    ("linkedin", "LinkedIn"),
    ("instagram", "Instagram"),
    ("discord", "Discord"),
    ("telegram", "Telegram"),
    ("matrix", "Matrix"),
    ("x", "X / Twitter"),
    ("bluesky", "Bluesky"),
    ("mastodon", "Mastodon"),
    ("signal", "Signal"),
    ("threads", "Threads"),
    ("facebook", "Facebook"),
    ("other", "Other social profile"),
]
SOCIAL_KEYS = tuple(key for key, _ in SOCIAL_CHANNELS)

# Operator-facing names. Team mailboxes use the email channel, not a new provider.
CONTACT_CHANNELS = {
    "inbox": "站内信",
    "email": "邮件",
    **dict(SOCIAL_CHANNELS),
    **{key: label for key, label in PLATFORMS.items() if key != "team_email"},
}
MANUAL_CHANNELS = {key: label for key, label in CONTACT_CHANNELS.items() if key != "inbox"}


class RegistrationQuerySet(models.QuerySet):
    def _active(self):
        now = timezone.now()
        return self.filter(
            campaign__active=True,
            campaign__ends_at__gt=now,
            campaign__owner__is_active=True,
            campaign__projects=F("project_id"),
            project__active=True,
            member__do_not_contact=False,
            contact_hold=False,
            consent_owner_id=F("campaign__owner_id"),
            consent_purpose=F("campaign__purpose"),
            verified_at__isnull=False,
            revoked_at__isnull=True,
            expires_at__gt=now,
            consent_at__lte=now,
        )

    @staticmethod
    def _shared():
        return Q(channel__in=SOCIAL_KEYS, share_consent_at=F("consent_at")) & ~Q(encrypted_value="")

    def eligible(self):
        return self._active().filter(
            Q(channel__in=("inbox", "email")) | self._shared(),
            confirmed_at__isnull=False,
        )

    def pending_social(self):
        return self._active().filter(
            self._shared(),
            confirmed_at__isnull=True,
            social_expires_at__gt=timezone.now(),
            disclosed_at__isnull=True,
            invitation__isnull=True,
        )


class Registration(models.Model):
    CHANNELS = [
        ("inbox", "Private inbox"),
        ("email", "Email + private inbox"),
        *SOCIAL_CHANNELS,
    ]
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="registrations")
    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="registrations")
    project = models.ForeignKey("directory.Project", on_delete=models.PROTECT)
    language = models.CharField(max_length=32, default="English")
    region = models.CharField(max_length=2, blank=True)
    proof_url = models.URLField(max_length=500)
    verified_at = models.DateTimeField(null=True, blank=True)
    channel = models.CharField(max_length=25, choices=CHANNELS, default="inbox")
    encrypted_value = models.TextField(blank=True)
    bot = models.ForeignKey("Sender", null=True, on_delete=models.PROTECT)
    encrypted_chat = models.TextField(blank=True)
    request_receipt = models.BooleanField(default=False)
    contact_hold = models.BooleanField(default=False)
    time_zone = models.CharField(max_length=64, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    consent_owner_id = models.BigIntegerField(editable=False)
    consent_purpose = models.TextField(editable=False)
    notice_version = models.CharField(max_length=10, default="0.2")
    consent_at = models.DateTimeField(default=timezone.now)
    share_consent_at = models.DateTimeField(null=True, blank=True)
    social_expires_at = models.DateTimeField(null=True, blank=True)
    disclosed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = RegistrationQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["campaign", "member"], name="one_signup_per_campaign")
        ]

    def save(self, *args, **kwargs):
        if self._state.adding:
            self.consent_owner_id = self.campaign.owner_id
            self.consent_purpose = self.campaign.purpose
        super().save(*args, **kwargs)

    @property
    def eligible(self):
        return type(self).objects.eligible().filter(pk=self.pk).exists()

    @property
    def is_social(self):
        return self.channel in SOCIAL_KEYS

    @property
    def can_message(self):
        return not self.is_social or bool(self.bot_id and self.encrypted_chat and self.bot.enabled)


class Invitation(models.Model):
    registration = models.OneToOneField(
        Registration, on_delete=models.CASCADE, related_name="invitation"
    )
    message = models.TextField()
    sent_at = models.DateTimeField(default=timezone.now)
    reply = models.TextField(blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)


class Sender(models.Model):
    CHANNELS = {"email": "邮件 · SMTP", "telegram": "Telegram Bot", "discord": "Discord 应用"}
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=64)
    channel = models.CharField(max_length=12, choices=CHANNELS)
    identity = models.CharField(max_length=250)
    credential = models.TextField(blank=True)
    verification = models.TextField(blank=True)
    enabled = models.BooleanField(default=False)
    daily_limit = models.PositiveSmallIntegerField(default=20)
    start_hour = models.PositiveSmallIntegerField(default=0)
    end_hour = models.PositiveSmallIntegerField(default=24)
    last_test = models.CharField(max_length=100, blank=True)

    def __str__(self):
        return self.name


class MessageTemplate(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=64)
    text = models.CharField(max_length=2000)
    channel = models.CharField(
        max_length=48, blank=True, default="", db_default="", choices=CONTACT_CHANNELS
    )


class ManualAccount(models.Model):
    """An operator's own public identity, never a credential or a bot destination."""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    channel = models.CharField(max_length=48, choices=MANUAL_CHANNELS)
    name = models.CharField(max_length=64)
    identity = models.CharField(max_length=250)
    enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["owner", "channel", "identity"], name="manual_identity")
        ]


class ContactEvent(models.Model):
    """Append-only timeline, independent of mutable delivery state and message bodies."""

    KINDS = {
        "registered": "已报名",
        "confirmed": "渠道已核验",
        "disclosed": "单次查看账号",
        "draft": "保存草稿",
        "ready": "加入队列",
        "delayed": "延后发送",
        "sent": "已提交",
        "cancelled": "已取消",
        "failed": "发送失败",
        "unknown": "结果待核实",
        "reply": "收到回复",
        "manual": "人工已联系",
        "external_reply": "站外已回复",
        "interested": "有合作意向",
        "scheduled": "已约时间",
        "declined": "对方已拒绝",
        "note": "跟进备注",
        "withdrawn": "已撤回授权",
        "held": "暂停联系",
    }
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="events")
    project = models.ForeignKey("directory.Project", on_delete=models.CASCADE)
    registration = models.ForeignKey(
        Registration, null=True, on_delete=models.CASCADE, related_name="events"
    )
    link = models.ForeignKey("directory.CommunityLink", null=True, on_delete=models.CASCADE)
    consent_at = models.DateTimeField(null=True)
    channel = models.CharField(max_length=48, choices=CONTACT_CHANNELS)
    kind = models.CharField(max_length=20, choices=KINDS)
    actor = models.CharField(
        max_length=10, choices={"owner": "负责人", "member": "报名人", "system": "系统"}
    )
    account = models.CharField(max_length=64, blank=True)
    template_name = models.CharField(max_length=64, blank=True)
    reason = models.CharField(max_length=160, blank=True)
    encrypted_note = models.TextField(blank=True)
    is_receipt = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["owner", "-created_at"], name="owner_timeline")]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(registration__isnull=False, link__isnull=True)
                    | Q(registration__isnull=True, link__isnull=False)
                ),
                name="one_contact_target",
            ),
            models.UniqueConstraint(
                fields=["registration"], condition=Q(kind="manual"), name="one_manual_invite"
            ),
            models.UniqueConstraint(
                fields=["campaign", "link"], condition=Q(kind="manual"), name="one_community_post"
            ),
        ]


class Delivery(models.Model):
    STATES = {
        "draft": "草稿",
        "ready": "待发送",
        "sending": "发送中",
        "sent": "已提交",
        "cancelled": "已取消",
        "failed": "失败",
        "unknown": "待核实",
    }
    registration = models.ForeignKey(Registration, on_delete=models.CASCADE, related_name="deliveries")
    sender = models.ForeignKey(Sender, null=True, on_delete=models.PROTECT)
    # Provenance only. Editing or deleting a template never changes approved copy.
    template_key = models.PositiveBigIntegerField(null=True)
    template_name = models.CharField(max_length=64, blank=True, default="", db_default="")
    purpose = models.CharField(max_length=20, choices={"invite": "合作邀请", "receipt": "自动报名确认"})
    consent_at = models.DateTimeField()
    channel = models.CharField(max_length=25)
    body = models.CharField(max_length=2000)
    state = models.CharField(max_length=16, choices=STATES, default="draft")
    reason = models.CharField(max_length=160, blank=True)
    run_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["registration", "purpose"], name="one_message_per_event")
        ]
        indexes = [models.Index(fields=["state", "run_at"], name="pending_messages")]
