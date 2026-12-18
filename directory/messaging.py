"""Owner-scoped workbench. Addresses are never returned to the compose form."""

import re
from datetime import UTC, datetime

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import get_connection
from django.core.paginator import Paginator
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import (
    require_http_methods,
    require_POST,
    require_safe,
)

from signups.bots import bot_request
from signups.delivery import OPEN, compose
from signups.models import Campaign, Delivery, MessageTemplate, Registration, Sender
from signups.services import seal

from .console import operator, page
from .models import Workspace
from .translation import english_draft


def contacts(owner):
    return (
        Registration.objects.eligible()
        .filter(campaign__owner=owner)
        .select_related("campaign", "invitation", "project", "bot")
    )


@operator
@require_safe
def inbox(request):
    owner = request.operator
    state = request.GET.get("state", "contacts")
    entries = contacts(owner)
    if pk := request.GET.get("campaign", ""):
        if pk.isascii() and pk.isdigit() and len(pk) < 18:
            entries = entries.filter(campaign_id=int(pk))
    if channel := request.GET.get("channel"):
        entries = entries.filter(channel=channel)
    if q := request.GET.get("q", "").strip()[:64]:
        match = (
            Q(project__full_name__icontains=q)
            | Q(campaign__title__icontains=q)
            | Q(region__iexact=q)
            | Q(language__iexact=q)
        )
        if q.isascii() and q.isdecimal() and len(q) < 18:
            match |= Q(pk=int(q))
        entries = entries.filter(match)
    jobs = Delivery.objects.filter(registration__in=entries).select_related(
        "registration__campaign", "registration__project", "sender"
    )
    if state in ("contacts", "threads"):
        data = (
            entries.order_by("-pk")
            if state == "contacts"
            else entries.filter(invitation__isnull=False, disclosed_at=None).order_by(
                "-invitation__sent_at"
            )
        )
    elif state in ("draft", "queue", "history"):
        statuses = {
            "draft": ["draft"],
            "queue": ["ready", "sending"],
            "history": ["sent", "failed", "unknown", "cancelled"],
        }
        data = jobs.filter(state__in=statuses[state]).order_by("-updated_at")
    else:
        return redirect("inbox")
    tabs = {
        "contacts": "已授权联系人",
        "threads": "会话",
        "draft": "草稿与审核",
        "queue": "待发送",
        "history": "发送记录",
    }
    return page(
        request,
        "inbox",
        "消息中心",
        "messages",
        state=state,
        tabs=tabs,
        rows=Paginator(data, 15).get_page(request.GET.get("page")),
        campaigns=Campaign.objects.filter(owner=owner),
        channels=Registration.CHANNELS,
        paused=Workspace.current().pause_delivery,
    )


@operator
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("body")
def compose_view(request, pk):
    owner = request.operator
    reg = get_object_or_404(contacts(owner), pk=pk)
    draft = reg.deliveries.filter(purpose="invite").first()
    editable = (
        reg.can_message
        and not hasattr(reg, "invitation")
        and (not draft or draft.state in ("draft", "failed", "cancelled"))
    )
    text = draft.body if draft else ""
    run_at = (
        draft.run_at.strftime("%Y-%m-%dT%H:%M")
        if draft and draft.state == "draft" and draft.run_at > timezone.now()
        else ""
    )
    source = ""
    senders = Sender.objects.filter(owner=owner, enabled=True, channel=reg.channel)
    selected = draft.sender_id if draft else None
    templates = MessageTemplate.objects.filter(owner=owner).order_by("name")
    if request.method == "POST":
        if not editable:
            raise PermissionDenied
        text = request.POST.get("body", "").strip()
        run_at = request.POST.get("run_at", "")
        action = request.POST.get("action")
        raw = request.POST.get("sender", "")
        selected = int(raw) if re.fullmatch("[0-9]{1,18}", raw) else None
        try:
            if raw and selected is None:
                raise ValidationError("请选择有效发送账号。")
            if action == "translate":
                converted = english_draft(text)
                if not converted or len(converted) > 2000:
                    raise ValidationError("请填写较短的中文内容，并确认已安装本机中译英模型。")
                source, text = text, converted
            elif action in ("save", "queue"):
                stamp = (
                    datetime.strptime(run_at, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)
                    if run_at
                    else timezone.now()
                )
                if run_at and stamp < timezone.now().replace(second=0, microsecond=0):
                    raise ValidationError("请填写未来的 UTC 时间，立即发送请留空。")
                sender = (
                    reg.bot
                    if reg.is_social
                    else (get_object_or_404(senders, pk=selected) if selected else None)
                )
                compose(owner, pk, text, stamp, sender, ready=action == "queue")
                messages.success(
                    request,
                    "已加入发送队列。" if action == "queue" else "已保存草稿，请核对原文后确认。",
                )
                return redirect("compose", pk)
        except (ValueError, ValidationError) as error:
            messages.error(
                request,
                error.messages[0] if isinstance(error, ValidationError) else "发送时间格式错误。",
            )
    return page(
        request,
        "compose",
        "沟通详情",
        "messages",
        r=reg,
        entry=draft,
        editable=editable,
        body=text,
        source=source,
        senders=senders,
        selected=selected,
        templates=templates,
        run_at=run_at,
        paused=Workspace.current().pause_delivery,
    )


@operator
@require_POST
def cancel(request, pk):
    entry = get_object_or_404(
        Delivery, pk=pk, registration__campaign__owner=request.operator, purpose="invite"
    )
    if Delivery.objects.filter(pk=entry.pk, state__in=OPEN).update(
        state="cancelled", reason="已由负责人取消", updated_at=timezone.now()
    ):
        messages.success(request, "已取消，未发送。")
    else:
        messages.error(request, "状态已变化，无法取消。")
    return redirect("inbox")


@operator
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("body")
def templates(request):
    entries = MessageTemplate.objects.filter(owner=request.operator)
    if request.method == "POST":
        if item := request.POST.get("delete"):
            if not re.fullmatch("[1-9][0-9]{0,17}", item):
                raise PermissionDenied
            get_object_or_404(entries, pk=item).delete()
        else:
            name = request.POST.get("name", "").strip()
            text = request.POST.get("body", "").strip()
            if 0 < len(name) <= 64 and 0 < len(text) <= 2000:
                entries.create(name=name, text=text, owner=request.operator)
            else:
                messages.error(request, "请填写模板名称和内容。")
        return redirect("templates")
    return page(request, "templates", "消息模板", "messages", entries=entries.order_by("-pk"))


def hours(request):
    try:
        limit, start, end = [
            int(request.POST.get(k, "")) for k in ("daily_limit", "start_hour", "end_hour")
        ]
        if 1 <= limit <= 500 and 0 <= start < end <= 24:
            return limit, start, end
    except ValueError:
        pass
    raise ValidationError("每日上限为 1–500，发送时段需在 UTC 0–24 时内，结束时间晚于开始时间。")


@sensitive_variables()
def new_account(request):
    channel = request.POST.get("channel")
    name = request.POST.get("name", "").strip()
    identity = request.POST.get("identity", "").strip()
    token = request.POST.get("credential", "").strip()
    check = request.POST.get("verification", "").strip()
    if not name or len(name) > 64 or channel not in Sender.CHANNELS or len(identity) > 250:
        raise ValidationError("请确认平台、账号名称和标识。")
    if channel == "email":
        validate_email(identity)
        if identity != settings.DEFAULT_FROM_EMAIL and not request.operator.is_superuser:
            raise ValidationError("自定义发件地址仅允许管理员配置。")
        token = check = ""
    elif settings.DEMO_MODE or not (
        request.is_secure() or request.get_host().split(":")[0] in ("localhost", "127.0.0.1")
    ):
        raise ValidationError("机器人密钥仅允许在 HTTPS 或本机正式环境设置。")
    elif channel == "telegram":
        identity = identity.lstrip("@")
        if (
            not re.fullmatch(r"[a-zA-Z0-9_]{5,32}", identity)
            or not re.fullmatch(r"[0-9]+:[\w-]{20,180}", token, re.ASCII)
            or not re.fullmatch(r"[\w-]{32,128}", check, re.ASCII)
        ):
            raise ValidationError("请检查机器人用户名、Token 和 32–128 位回调密钥。")
    elif (
        not re.fullmatch("[0-9]{15,22}", identity)
        or not re.fullmatch(r"[\w.-]{30,250}", token, re.ASCII)
        or not re.fullmatch("[a-fA-F0-9]{64}", check)
    ):
        raise ValidationError("请检查 Discord Application ID、Bot Token 和公钥。")
    limit, start, end = hours(request)
    Sender.objects.create(
        owner=request.operator,
        name=name,
        channel=channel,
        identity=identity,
        credential=seal(token),
        verification=seal(check),
        daily_limit=limit,
        start_hour=start,
        end_hour=end,
    )


def test_account(row):
    try:
        if row.channel == "email":
            if not settings.EMAIL_BACKEND.endswith("smtp.EmailBackend"):
                raise ValidationError("SMTP 未配置")
            with get_connection(fail_silently=False):
                pass
        elif row.channel == "telegram":
            if bot_request(row, "GET", "getMe")["username"].casefold() != row.identity.casefold():
                raise ValidationError("机器人不匹配")
        elif bot_request(row, "GET", "users/@me")["id"] != row.identity:
            raise ValidationError("应用不匹配")
        row.last_test = "连接正常"
    except Exception:
        row.last_test = "连接失败，请检查平台凭据和网络配置"
        row.enabled = False
    row.save(update_fields=["last_test", "enabled"])


@operator
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("credential", "verification")
def accounts(request):
    rows = Sender.objects.filter(owner=request.operator).order_by("name")
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "new":
                new_account(request)
                messages.success(request, "账号已保存，测试成功后可手动启用。")
            else:
                if not re.fullmatch("[1-9][0-9]{0,17}", request.POST.get("id", "")):
                    raise PermissionDenied
                row = get_object_or_404(rows, pk=request.POST.get("id"))
                if action == "test" and not settings.DEMO_MODE:
                    test_account(row)
                elif action in ("enable", "disable", "revoke"):
                    with transaction.atomic():
                        row = rows.select_for_update().get(pk=row.pk)
                        row.enabled = action == "enable"
                        if row.enabled and row.last_test != "连接正常":
                            raise ValidationError("请先成功测试连接。")
                        if not row.enabled:
                            row.delivery_set.filter(state__in=OPEN).update(
                                state="cancelled", reason="发送账号已停用"
                            )
                        if action == "revoke":
                            row.last_test = "已解绑"
                            row.credential = row.verification = ""
                            row.registration_set.update(encrypted_chat="")
                        row.save()
                elif action == "limits":
                    row.daily_limit, row.start_hour, row.end_hour = hours(request)
                    row.save(update_fields=["daily_limit", "start_hour", "end_hour"])
        except ValidationError as error:
            messages.error(request, error.messages[0])
        return redirect("accounts")
    return page(
        request,
        "accounts",
        "发送账号",
        "messages",
        accounts=rows,
        channels=Sender.CHANNELS,
        smtp=settings.EMAIL_BACKEND.endswith("smtp.EmailBackend"),
    )
