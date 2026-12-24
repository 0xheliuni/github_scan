"""Start an outreach using a verified project channel, or an existing signup grant."""

import re

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import (
    require_http_methods,
    require_POST,
    require_safe,
)

from signups.activity import registration_event
from signups.delivery import cancel_pending
from signups.models import (
    CONTACT_CHANNELS,
    Campaign,
    ContactEvent,
    ManualAccount,
    Registration,
)
from signups.services import _lock_registration, seal, unseal

from .console import approved, operator, page
from .message_forms import selected_template, template_options
from .models import CommunityLink, Project, Workspace

FOLLOW_UP = ("external_reply", "interested", "scheduled")


def _number(value):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", value):
        raise Http404
    return int(value)


def _events(owner):
    return ContactEvent.objects.filter(owner=owner, campaign__owner=owner)


def timeline(owner, events):
    # Metadata remains searchable after withdrawal. Never revive a note from an older grant.
    valid = Registration.objects.eligible().filter(
        pk=OuterRef("registration_id"),
        consent_at=OuterRef("consent_at"),
        project_id=OuterRef("project_id"),
        campaign_id=OuterRef("campaign_id"),
        campaign__owner=owner,
    )
    link = CommunityLink.objects.filter(
        approved(),
        pk=OuterRef("link_id"),
        project__active=True,
        missing=False,
        project__campaigns=OuterRef("campaign_id"),
        project__campaigns__active=True,
        project__campaigns__ends_at__gt=timezone.now(),
    ).exclude(purpose="")
    return events.select_related("project", "campaign").annotate(
        current=Exists(valid), available=Exists(link)
    )


def show_notes(rows):
    for event in rows:
        if event.encrypted_note and (event.current or event.link_id):
            try:
                event.note = unseal(event.encrypted_note)
            except ValidationError:
                event.note = "备注暂不可用"
    return rows


@operator
@require_safe
def log(request):
    owner = request.operator
    events = _events(owner)
    for key in ("registration", "campaign", "project", "link"):
        if value := request.GET.get(key):
            events = events.filter(**{key + "_id": _number(value)})
    for key in ("channel", "kind"):
        if value := request.GET.get(key):
            events = events.filter(**{key: value})
    if q := request.GET.get("q", "").strip()[:64]:
        match = (
            Q(project__full_name__icontains=q)
            | Q(campaign__title__icontains=q)
            | Q(account__icontains=q)
            | Q(template_name__icontains=q)
        )
        if re.fullmatch(r"#?[1-9][0-9]{0,17}", q):
            match |= Q(registration_id=int(q.lstrip("#")))
        events = events.filter(match)
    rows = Paginator(timeline(owner, events), 20).get_page(request.GET.get("page"))
    show_notes(rows.object_list)
    return page(
        request,
        "contact_log",
        "联系日志",
        rows=rows,
        kinds=ContactEvent.KINDS,
        campaigns=Campaign.objects.filter(owner=owner).order_by("-pk"),
        channels=CONTACT_CHANNELS,
    )


def _active_campaigns(owner):
    return Campaign.objects.filter(owner=owner, active=True, ends_at__gt=timezone.now())


def _links(campaign):
    return CommunityLink.objects.filter(
        approved(), project__active=True, missing=False, project__campaigns=campaign
    ).exclude(purpose="")


@operator
@require_safe
def start(request):
    owner = request.operator
    campaigns = _active_campaigns(owner).order_by("-pk")
    contacts = Registration.objects.eligible().filter(campaign__owner=owner)
    project = None
    if key := request.GET.get("project"):
        project = get_object_or_404(Project, pk=_number(key), active=True)
        campaigns = campaigns.filter(projects=project)
        contacts = contacts.filter(project=project)
    key = request.GET.get("campaign")
    campaign = get_object_or_404(campaigns, pk=_number(key)) if key else campaigns.first()
    links = CommunityLink.objects.none()
    if campaign:
        contacts = contacts.filter(campaign=campaign)
        logged = _events(owner).filter(campaign=campaign, link=OuterRef("pk"))
        links = (
            _links(campaign)
            .select_related("project")
            .annotate(
                contacted=Exists(logged.filter(kind="manual")),
                declined=Exists(logged.filter(kind="declined")),
            )
        )
        if project:
            links = links.filter(project=project)
        if q := request.GET.get("q", "").strip()[:80]:
            links = links.filter(
                Q(project__full_name__icontains=q) | Q(purpose__icontains=q) | Q(platform__icontains=q)
            )
    return page(
        request,
        "start",
        "建立联系",
        campaigns=campaigns,
        campaign=campaign,
        project=project,
        rows=Paginator(links.order_by("project__full_name", "platform", "pk"), 12).get_page(
            request.GET.get("page")
        ),
        count=contacts.count(),
        oauth_ready=bool(
            settings.DEMO_MODE or (settings.GITHUB_CLIENT_ID and settings.GITHUB_CLIENT_SECRET)
        ),
    )


def _choices(contacted, manual):
    keys = (["manual"] if manual and not contacted else []) + ["note"]
    if contacted:
        keys.extend(FOLLOW_UP)
    keys.append("declined")
    return {key: ContactEvent.KINDS[key] for key in keys}


def _context(request, campaign, project, channel, events, *, manual, contacted):
    owner = request.operator
    closed = events.filter(kind="declined").exists()
    context = {
        "channel_label": CONTACT_CHANNELS.get(channel, channel),
        "channel": channel,
        "events": show_notes(timeline(owner, events)[:8]),
        "outcomes": {} if closed else _choices(contacted, manual),
        "contacted": contacted,
        "closed": closed,
    }
    if manual and not contacted and not closed:
        context.update(
            manual_mode=True,
            manual_accounts=ManualAccount.objects.filter(
                owner=owner, channel=channel, enabled=True
            ).order_by("name", "pk"),
            templates=template_options(request, channel, project, campaign),
        )
    return context


def registration_context(request, reg):
    events = _events(request.operator).filter(registration=reg, consent_at=reg.consent_at)
    contacted = (
        events.filter(kind="manual").exists() if reg.disclosed_at else hasattr(reg, "invitation")
    )
    return _context(
        request,
        reg.campaign,
        reg.project,
        reg.channel,
        events,
        manual=bool(reg.disclosed_at and reg.is_social and not reg.bot_id),
        contacted=contacted,
    )


def _save_result(request, event, choices):
    data = request.POST
    kind = data.get("kind", "")
    if kind not in choices:
        raise ValidationError("记录类型无效或已经联系，请刷新后核对日志。")
    note = data.get("note", "").strip()
    if (kind == "note" and not note) or len(note) > 500 or "\x00" in note:
        raise ValidationError("请填写 1–500 字的跟进备注。")
    if kind == "manual":
        if data.get("confirm") != "yes" or Workspace.current().pause_delivery:
            raise ValidationError("请确认实际已在站外联系，且当前未暂停发送。")
        account = get_object_or_404(
            ManualAccount.objects.select_for_update(),
            pk=_number(data.get("account", "")),
            owner=request.operator,
            enabled=True,
            channel=event.channel,
        )
        event.account = account.name
        if template := selected_template(request, event.channel):
            event.template_name = template.name
    event.kind = kind
    event.encrypted_note = seal(note)
    event.save()
    messages.success(request, "已写入联系日志，系统没有发送消息。")


@operator
@require_POST
@sensitive_post_parameters("note")
def result(request, pk):
    get_object_or_404(Registration.objects.eligible(), campaign__owner=request.operator, pk=pk)
    try:
        with transaction.atomic():
            reg = _lock_registration(request.operator, pk)
            if not reg.eligible or request.POST.get("grant") != reg.consent_at.isoformat():
                raise ValidationError("报名偏好已变更，请刷新后核对。")
            manual = bool(reg.disclosed_at and reg.is_social and not reg.bot_id)
            contacted = (
                reg.events.filter(kind="manual").exists() if manual else hasattr(reg, "invitation")
            )
            event = registration_event(reg, "", "owner")
            _save_result(request, event, _choices(contacted, manual))
            if event.kind == "declined":
                reg.contact_hold = True
                reg.save(update_fields=["contact_hold"])
                cancel_pending(Registration.objects.filter(pk=pk), "负责人记录对方已拒绝")
                return redirect(reverse("contact_log") + f"?registration={pk}")
    except ValidationError as error:
        messages.error(request, error.messages[0])
    return redirect(reverse("compose", args=[pk]) + "#timeline")


@operator
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("note", "body")
@transaction.atomic
def community(request, pk, link_id):
    owner = request.operator
    campaigns = _active_campaigns(owner)
    writing = request.method == "POST"
    campaign = get_object_or_404(campaigns.select_for_update() if writing else campaigns, pk=pk)
    links = _links(campaign).select_related("project")
    link = get_object_or_404(links.select_for_update() if writing else links, pk=link_id)
    channel = "email" if link.platform == "team_email" else link.platform
    events = _events(owner).filter(campaign=campaign, link=link)
    if writing:
        try:
            if (
                events.filter(kind="declined").exists()
                or request.POST.get("version") != link.updated_at.isoformat()
            ):
                raise ValidationError("入口已变更或对方已拒绝，请核对当前状态。")
            event = ContactEvent(
                owner=owner,
                campaign=campaign,
                link=link,
                channel=channel,
                project=link.project,
                actor="owner",
            )
            _save_result(request, event, _choices(events.filter(kind="manual").exists(), True))
        except ValidationError as error:
            messages.error(request, error.messages[0])
        return redirect("community_contact", pk, link_id)
    return page(
        request,
        "community_contact",
        "联系项目社区",
        "start",
        link=link,
        campaign=campaign,
        paused=Workspace.current().pause_delivery,
        **_context(
            request,
            campaign,
            link.project,
            channel,
            events,
            manual=True,
            contacted=events.filter(kind="manual").exists(),
        ),
    )
