"""Write contact metadata in the same transaction as the action being recorded."""

from .models import ContactEvent


def registration_event(reg, kind, actor="member", **extra):
    return ContactEvent(
        owner_id=reg.consent_owner_id,
        campaign_id=reg.campaign_id,
        registration_id=reg.pk,
        project_id=reg.project_id,
        consent_at=reg.consent_at,
        channel=reg.channel,
        kind=kind,
        actor=actor,
        **extra,
    )


def record(reg, kind, actor="member", **extra):
    registration_event(reg, kind, actor, **extra).save()


def delivery_event(item, actor="system"):
    account = (
        item.sender.name
        if item.sender_id
        else {"inbox": "站内信", "email": "系统 SMTP"}.get(item.channel, "")
    )
    kind = "delayed" if item.state == "ready" and item.reason else item.state
    event = registration_event(
        item.registration,
        kind,
        actor,
        is_receipt=item.purpose == "receipt",
        account=account,
        template_name=item.template_name,
        reason=item.reason,
    )
    event.channel, event.consent_at = item.channel, item.consent_at
    return event
