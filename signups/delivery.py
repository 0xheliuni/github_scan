"""One invitation per registration. Persist intent before irreversible provider I/O."""

from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from directory.models import Workspace

from .activity import delivery_event, registration_event
from .bots import submit_bot
from .models import ContactEvent, Delivery, Invitation, Registration, Sender
from .services import _lock_registration, unseal

OPEN = ("draft", "ready")


@transaction.atomic
def mark_many(qs, state, reason, actor="system"):
    # Serialize against the worker claiming a ready message. Never log a lost race.
    rows = list(
        qs.select_for_update(of=("self",)).select_related("registration", "sender").order_by("pk")
    )
    if not rows:
        return 0
    for item in rows:
        item.state, item.reason = state, reason
    Delivery.objects.filter(pk__in=[item.pk for item in rows]).update(
        state=state, reason=reason, updated_at=timezone.now()
    )
    ContactEvent.objects.bulk_create([delivery_event(item, actor) for item in rows])
    return len(rows)


def cancel_pending(qs, reason="授权已变更"):
    return mark_many(Delivery.objects.filter(registration__in=qs, state__in=OPEN), "cancelled", reason)


@transaction.atomic
def hold_contact(github_id, restriction):
    # Only suppress existing grants. Never create a member from a public profile.
    rows = Registration.objects.filter(
        member__github_id=github_id, revoked_at=None, expires_at__gt=timezone.now(), contact_hold=False
    )
    if restriction == "dm":
        rows = rows.exclude(channel="email")
    entries = list(rows.select_for_update())
    if entries:
        held = Registration.objects.filter(pk__in=[reg.pk for reg in entries])
        held.update(contact_hold=True)
        cancel_pending(held, "公开资料明确拒绝联系")
        ContactEvent.objects.bulk_create(
            [
                registration_event(reg, "held", "system", reason="公开资料明确拒绝联系")
                for reg in entries
            ]
        )


@transaction.atomic
def schedule_receipt(reg):
    if (
        reg.request_receipt
        and reg.confirmed_at
        and reg.channel in ("inbox", "email")
        and Workspace.current().confirmations
        and reg.eligible
    ):
        item, created = Delivery.objects.get_or_create(
            registration=reg,
            purpose="receipt",
            defaults=dict(
                consent_at=reg.consent_at,
                channel=reg.channel,
                state="ready",
                body="Your registration is confirmed. You can change your preferences or withdraw on the signup page.",
            ),
        )
        if created:
            delivery_event(item).save()


def available(reg, sender):
    if not reg.eligible or not reg.can_message:
        return False
    if reg.is_social and (
        not sender or reg.bot_id != sender.pk or reg.share_consent_at != reg.consent_at
    ):
        return False
    if sender and (
        not sender.enabled or sender.channel != reg.channel or sender.owner_id != reg.campaign.owner_id
    ):
        return False
    return True


@transaction.atomic
def compose(owner, reg_id, body, run_at, sender=None, ready=False, *, template=None, consent=None):
    reg = _lock_registration(owner, reg_id)
    if consent is not None and reg.consent_at != consent:
        raise ValidationError("报名偏好已变更，请刷新后重新核对。")
    if template and (template.owner_id != owner.pk or template.channel not in ("", reg.channel)):
        raise ValidationError("模板与本次渠道不匹配。")
    if sender:
        if not isinstance(sender, Sender):
            raise ValidationError("人工账号不能用于系统投递。")
        sender = Sender.objects.select_for_update().get(pk=sender.pk)
    if not available(reg, sender) or hasattr(reg, "invitation"):
        raise ValidationError("未获得有效发送授权，或者已邀请。")
    if "{{" in body or "}}" in body:
        raise ValidationError("请先将模板变量替换为实际内容。")
    if not body.strip() or len(body) > 2000 or run_at >= min(reg.expires_at, reg.campaign.ends_at):
        raise ValidationError("请填写 1–2,000 字，并将时间设在授权有效期内。")
    if ready and Workspace.current().pause_delivery:
        raise ValidationError("管理员已暂停发送。")
    existing = reg.deliveries.select_for_update().filter(purpose="invite").first()
    if existing and existing.state not in ("draft", "failed", "cancelled"):
        raise ValidationError("这条邀请已提交，请勿重复发送。")
    item = existing or Delivery(registration=reg, purpose="invite")
    item.channel = reg.channel
    item.consent_at = reg.consent_at
    item.body = body.strip()
    item.run_at = run_at
    item.sender = sender
    item.template_key = template.pk if template else None
    item.template_name = template.name if template else ""
    item.state = "ready" if ready else "draft"
    item.reason = ""
    item.save()
    delivery_event(item, "owner").save()
    return item


def _mark(item, state, reason):
    item.state, item.reason = state, reason
    item.save(update_fields=["state", "reason", "updated_at"])
    delivery_event(item).save()


def _provider(item, reg):
    if settings.DEMO_MODE:
        return "演示 · 仅站内记录"
    if reg.channel == "inbox":
        return "已写入站内信"
    if reg.channel == "email":
        if settings.EMAIL_BACKEND.endswith(("filebased.EmailBackend", "console.EmailBackend")):
            raise ValidationError("未配置正式 SMTP，未发送。")
        subject = (
            "Registration confirmed" if item.purpose == "receipt" else "Your contributor invitation"
        )
        source = item.sender.identity if item.sender else settings.DEFAULT_FROM_EMAIL
        if not send_mail(subject, item.body, source, [unseal(reg.encrypted_value)]):
            raise ValidationError("邮件未被接受。")
        return "已提交邮件服务器 · 非送达回执"
    submit_bot(item.sender, reg, item.body)
    return "平台已接受 · 非已读回执"


@transaction.atomic
def _dispatch(pk):
    # Lock the same member and campaign as withdrawal and registration edits.
    # A durable 'sending' marker remains if the process dies after provider acceptance.
    first = Delivery.objects.select_related("registration__campaign__owner").get(pk=pk)
    owner = first.registration.campaign.owner
    if not owner.is_active or not (owner.is_staff or settings.DEMO_MODE):
        _mark(first, "cancelled", "活动负责人已停用")
        return
    reg = _lock_registration(owner, first.registration_id)
    item = Delivery.objects.select_for_update().get(pk=pk, state="sending")
    item.registration = reg
    config = Workspace.current()
    if (
        item.consent_at != reg.consent_at
        or item.channel != reg.channel
        or not available(reg, item.sender)
        or (item.purpose == "invite" and hasattr(reg, "invitation"))
        or (
            item.purpose == "receipt"
            and (not config.confirmations or not reg.request_receipt or reg.is_social)
        )
    ):
        _mark(item, "cancelled", "授权、活动或渠道失效，或已邀请")
        return
    if config.pause_delivery:
        _mark(item, "ready", "全局暂停")
        return
    now = timezone.now()
    if item.sender_id:
        account = Sender.objects.select_for_update().get(pk=item.sender_id)
        if not account.enabled:
            _mark(item, "cancelled", "发送账号已停用")
            return
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        limited = (
            Delivery.objects.filter(sender=account, submitted_at__gte=day).count()
            >= account.daily_limit
        )
        if limited or not account.start_hour <= now.hour < account.end_hour:
            shift = int(limited or now.hour >= account.end_hour)
            item.run_at = day + timedelta(days=shift, hours=account.start_hour)
            item.save(update_fields=["run_at"])
            _mark(item, "ready", "等待发送时段或每日额度恢复")
            return
    try:
        reason = _provider(item, reg)
    except ValidationError as exc:
        _mark(item, "failed", exc.messages[0])
        return
    except Exception:
        _mark(item, "unknown", "投递结果不确定，请先核实，不会自动重发。")
        return
    item.submitted_at = timezone.now()
    item.state, item.reason = "sent", reason
    item.save()
    delivery_event(item).save()
    if item.purpose == "invite":
        Invitation.objects.create(registration=reg, message=item.body, sent_at=item.submitted_at)


def send_next(only=None):
    now = timezone.now()
    if Workspace.current().pause_delivery:
        return False
    due = Delivery.objects.filter(state="ready", run_at__lte=now)
    if only is not None:
        due = due.filter(pk=only)
    pk = due.order_by("run_at", "pk").values_list("pk", flat=True).first()
    if not pk or not due.filter(pk=pk).update(state="sending", updated_at=now):
        return False
    try:
        _dispatch(pk)
    except (PermissionDenied, Delivery.DoesNotExist, Registration.DoesNotExist):
        mark_many(Delivery.objects.filter(pk=pk, state="sending"), "cancelled", "授权已失效")
    return True


def cleanup():
    now = timezone.now()
    mark_many(
        Delivery.objects.filter(state="sending", updated_at__lt=now - timedelta(minutes=10)),
        "unknown",
        "进程中断，发送结果待核实，禁止自动重发",
    )
    expired = Registration.objects.filter(
        Q(expires_at__lte=now)
        | Q(revoked_at__isnull=False)
        | Q(campaign__active=False)
        | Q(campaign__ends_at__lte=now)
        | Q(member__do_not_contact=True)
    )
    cancel_pending(expired, "报名或活动已过期")
    ContactEvent.objects.filter(registration__in=expired).exclude(encrypted_note="").update(
        encrypted_note=""
    )
    expired.exclude(encrypted_value="", encrypted_chat="").update(encrypted_value="", encrypted_chat="")
