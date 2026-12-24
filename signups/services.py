import base64
import secrets
from datetime import timedelta

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .activity import record
from .models import SOCIAL_KEYS, Campaign, Delivery, Invitation, Member, Registration


def _cipher():
    key = salted_hmac("signup.data.v1", "contact", algorithm="sha256").digest()
    return Fernet(base64.urlsafe_b64encode(key))


def seal(value):
    return _cipher().encrypt(value.encode()).decode() if value else ""


def unseal(value, ttl=None):
    try:
        return _cipher().decrypt(value.encode(), ttl=ttl).decode()
    except InvalidToken:
        raise ValidationError("Please reconnect your account.") from None


def _deliver(subject, body, address):
    try:
        return send_mail(subject, body, None, [address], fail_silently=True) == 1
    except OSError:
        return False


def issue_code(reg):
    if not cache.add(f"otp:limit:{reg.member_id}", True, 60):
        raise ValidationError("Please wait one minute before requesting another code.")
    code = f"{secrets.randbelow(100000000):08d}"
    if not settings.DEMO_MODE:
        address = unseal(reg.encrypted_value)
        recipient = salted_hmac("signup.otp", address.lower(), algorithm="sha256").hexdigest()
        if not cache.add(f"otp:recipient:{recipient}", True, 60):
            raise ValidationError("Please wait one minute before requesting another code.")
        if not _deliver(
            "Confirm your email for the contributor interview",
            f"Verification code: {code}\nExpires in 10 minutes. Ignore this if you did not sign up.",
            address,
        ):
            raise ValidationError("Email could not be delivered. Try again later or use the inbox.")
    cache.set(f"otp:{reg.pk}", (code, reg.encrypted_value), timeout=600)
    cache.set(f"otp:tries:{reg.pk}", 0, timeout=600)
    return code if settings.DEMO_MODE else None


@transaction.atomic
def confirm_code(reg, code):
    key = f"otp:{reg.pk}"
    challenge = cache.get(key)
    if not challenge or challenge[1] != reg.encrypted_value:
        raise ValidationError("Request a new verification code.")
    try:
        tries = cache.incr(f"otp:tries:{reg.pk}")
    except ValueError:
        tries = 6
    if tries > 5:
        cache.delete(key)
        raise ValidationError("Request a new verification code.")
    if not secrets.compare_digest(code.encode(), challenge[0].encode()):
        raise ValidationError("That verification code did not match.")
    reg.confirmed_at = timezone.now()
    reg.save(update_fields=["confirmed_at"])
    record(reg, "confirmed")
    from .delivery import schedule_receipt

    schedule_receipt(reg)
    cache.delete(key)


@transaction.atomic
def register(member, campaign, data):
    from .delivery import cancel_pending, schedule_receipt

    member = Member.objects.select_for_update().get(pk=member.pk)
    current = Campaign.objects.select_for_update().get(pk=campaign.pk)
    if (
        member.do_not_contact
        or not current.is_open
        or current.purpose != campaign.purpose
        or current.owner_id != campaign.owner_id
        or not current.projects.filter(pk=data["project"].pk, active=True).exists()
    ):
        raise ValidationError("This signup is no longer available.")
    old = Registration.objects.select_for_update().filter(member=member, campaign=current).first()
    if old and hasattr(old, "invitation"):
        raise ValidationError("An invitation already exists.")
    if old:
        if old.deliveries.filter(state__in=["unknown", "sending"]).exists():
            raise ValidationError("A prior message is being checked. You may still withdraw.")
        cancel_pending(Registration.objects.filter(pk=old.pk), "报名偏好已变更")
        old.deliveries.filter(state__in=["cancelled", "failed"]).delete()
        old.events.exclude(encrypted_note="").update(encrypted_note="")
    social = data["channel"] in SOCIAL_KEYS
    if social and (not data.get("share") or not data.get("contact")):
        raise ValidationError("To use this profile you must explicitly agree to share it.")
    bot = data.get("bot")
    if bot and (
        not social
        or not data.get("bot_consent")
        or bot.owner_id != current.owner_id
        or bot.channel != data["channel"]
        or not bot.enabled
    ):
        raise ValidationError("This messaging channel is unavailable.")
    now = timezone.now()
    expires = min(now + timedelta(days=90), current.ends_at)
    reg, _ = Registration.objects.update_or_create(
        member=member,
        campaign=current,
        defaults={
            "region": data["region"].upper(),
            "language": data["language"],
            "project": data["project"],
            "proof_url": data["proof_url"],
            "verified_at": now,
            "consent_at": now,
            "revoked_at": None,
            "consent_owner_id": current.owner_id,
            "consent_purpose": current.purpose,
            "expires_at": expires,
            "share_consent_at": now if social else None,
            "social_expires_at": min(now + timedelta(hours=24), expires) if social else None,
            "channel": data["channel"],
            "encrypted_value": seal(data["contact"]),
            "bot": bot,
            "encrypted_chat": "",
            "time_zone": data.get("time_zone", ""),
            "contact_hold": False,
            "request_receipt": bool(data.get("request_receipt") and not social),
            "confirmed_at": now if data["channel"] == "inbox" else None,
        },
    )
    record(reg, "registered", reason="报名偏好已更新" if old else "")
    if reg.confirmed_at:
        record(reg, "confirmed", "system")
    schedule_receipt(reg)
    return reg


def withdraw(reg):
    """Called inside the member + registration lock by the portal and bot commands."""
    from .delivery import cancel_pending

    if reg.revoked_at:
        return
    cancel_pending(Registration.objects.filter(pk=reg.pk), "报名人已撤回授权")
    reg.revoked_at, reg.encrypted_value, reg.encrypted_chat = timezone.now(), "", ""
    reg.save(update_fields=["revoked_at", "encrypted_value", "encrypted_chat"])
    reg.events.exclude(encrypted_note="").update(encrypted_note="")
    record(reg, "withdrawn")


def accept_reply(reg, text, account="站内信"):
    if not Invitation.objects.filter(registration=reg, replied_at=None).update(
        reply=text, replied_at=timezone.now()
    ):
        return False
    record(reg, "reply", account=account)
    return True


def _lock_registration(owner, registration_id):
    """The caller must hold a transaction. Lock in the same order as registration edits."""
    if not owner.is_authenticated or not owner.is_active:
        raise PermissionDenied
    row = Registration.objects.filter(pk=registration_id, campaign__owner=owner).first()
    if not row:
        raise PermissionDenied
    Member.objects.select_for_update().get(pk=row.member_id)
    campaign = Campaign.objects.select_for_update().get(pk=row.campaign_id)
    reg = Registration.objects.select_for_update().get(pk=row.pk)
    if campaign.owner_id != owner.pk:
        raise PermissionDenied
    return reg


def _reference(reg):
    # The encrypted value has a fresh random IV for every save, so edits invalidate
    # old references even when users submit an identical username a second time.
    payload = f"{reg.pk}:{reg.member_id}:{reg.campaign_id}:{reg.channel}:{reg.encrypted_value}"
    digest = salted_hmac("signups.social-reference.v1", payload, algorithm="sha256").digest()
    return base64.b32encode(digest).decode("ascii")[:12]


def social_reference(member, registration_id):
    pending = Registration.objects.pending_social().filter(member=member, pk=registration_id).first()
    return _reference(pending) if pending else None


@transaction.atomic
def confirm_social(owner, registration_id, reference, observed):
    reg = _lock_registration(owner, registration_id)
    if reg.bot_id or not Registration.objects.pending_social().filter(pk=reg.pk).exists():
        raise ValidationError("核验申请已过期、已处理或授权失效。")
    # Both values must come from the independently received social message. Avoid
    # signaling which field matched or revealing the stored handle on failure.
    valid_ref = secrets.compare_digest(_reference(reg).encode(), (reference or "").encode())
    valid_handle = secrets.compare_digest(
        unseal(reg.encrypted_value).encode(), (observed or "").encode()
    )
    if not (valid_ref and valid_handle):
        raise ValidationError("核验编号或发送者账号不匹配。请核对原始消息。")
    reg.confirmed_at = timezone.now()
    reg.save(update_fields=["confirmed_at"])
    record(reg, "confirmed", "owner")
    return reg


@transaction.atomic
def reveal_social(owner, registration_id):
    reg = _lock_registration(owner, registration_id)
    if (
        reg.bot_id
        or not reg.is_social
        or not reg.eligible
        or reg.disclosed_at
        or hasattr(reg, "invitation")
    ):
        raise ValidationError("社交渠道尚未核验、授权失效或已经查看。")
    handle = unseal(reg.encrypted_value)
    now = timezone.now()
    if not Registration.objects.filter(pk=reg.pk, disclosed_at=None).update(disclosed_at=now):
        raise ValidationError("该账号已查看。")
    Invitation.objects.create(
        registration=reg,
        sent_at=now,
        message=(
            f"The organizer viewed your verified {reg.get_channel_display()} profile "
            "for this campaign. This is a record of the one-time disclosure. "
            "No social message was sent by this app."
        ),
    )
    record(reg, "disclosed", "owner", reason="仅查看，不代表已发送")
    return handle


@transaction.atomic
def invite(owner, registration_id, message):
    reg = _lock_registration(owner, registration_id)
    from directory.models import Workspace

    if (
        Workspace.current().pause_delivery
        or Delivery.objects.filter(registration=reg, purpose="invite")
        .exclude(state="cancelled")
        .exists()
    ):
        raise ValidationError("发送已暂停，或已有消息，请前往消息中心处理。")
    if reg.is_social or not reg.eligible:
        raise ValidationError("报名未核验、已撤回或授权失效。")
    if not message.strip() or len(message) > 2000:
        raise ValidationError("请输入 1 至 2000 字的邀请内容。")
    item, created = Invitation.objects.get_or_create(
        registration=reg, defaults={"message": message.strip()}
    )
    if not created:
        raise ValidationError("已邀请过该贡献者。")
    if reg.channel == "email" and not settings.DEMO_MODE:
        if not _deliver("Your contributor invitation", item.message, unseal(reg.encrypted_value)):
            raise ValidationError("邮件投递失败。")
    record(reg, "sent", "owner", account="系统 SMTP" if reg.channel == "email" else "站内信")
    return item
