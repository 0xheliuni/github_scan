from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone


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


class Invitation(models.Model):
    registration = models.OneToOneField(
        Registration, on_delete=models.CASCADE, related_name="invitation"
    )
    message = models.TextField()
    sent_at = models.DateTimeField(default=timezone.now)
    reply = models.TextField(blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)
