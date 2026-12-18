"""Only provider-authenticated private conversations can become bot destinations."""

import json
import re
import secrets
import time

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST

from .models import Invitation, Registration, Sender
from .services import _lock_registration, _reference, seal, unseal


@sensitive_variables()
def bot_request(sender, method, path, body=None):
    if settings.DEMO_MODE:
        raise ValidationError("演示环境不连接外部平台。")
    token = unseal(sender.credential)
    if sender.channel == "telegram":
        url = f"https://api.telegram.org/bot{token}/{path}"
        headers = {}
    elif sender.channel == "discord":
        url = f"https://discord.com/api/v10/{path}"
        headers = {"Authorization": f"Bot {token}"}
    else:
        raise ValidationError("不支持的渠道。")
    res = requests.request(
        method, url, json=body, headers=headers, allow_redirects=False, timeout=(4, 10)
    )
    if 400 <= res.status_code < 500:
        raise ValidationError("平台拒绝本次请求，请检查权限、限额和账号状态。")
    if res.status_code not in (200, 201):
        raise ValueError("Unknown provider response")
    data = res.json()
    if sender.channel == "telegram":
        if data.get("ok") is not True:
            raise ValidationError("Telegram 未接受请求。")
        return data["result"]
    return data


def submit_bot(sender, reg, text):
    chat = unseal(reg.encrypted_chat)
    if not re.fullmatch("[1-9][0-9]{0,20}", chat):
        raise ValidationError("没有有效的私聊绑定。")
    if sender.channel == "telegram":
        data = bot_request(
            sender,
            "POST",
            "sendMessage",
            {"chat_id": chat, "text": text, "link_preview_options": {"is_disabled": True}},
        )
        if not data.get("message_id"):
            raise ValueError
    else:
        data = bot_request(
            sender,
            "POST",
            f"channels/{chat}/messages",
            {"content": text, "allowed_mentions": {"parse": []}},
        )
        if not data.get("id"):
            raise ValueError


@transaction.atomic
def bind(sender, code, username, chat):
    match = re.fullmatch(r"([1-9][0-9]{0,17})_([A-Z2-7]{12})", code)
    if not match or not username or not re.fullmatch(r"[1-9][0-9]{0,20}", chat):
        return False
    try:
        reg = _lock_registration(sender.owner, int(match[1]))
    except PermissionDenied:
        return False
    if (
        not Registration.objects.pending_social()
        .filter(pk=reg.pk, bot=sender, bot__enabled=True, channel=sender.channel)
        .exists()
    ):
        return False
    if (
        not secrets.compare_digest(_reference(reg), match[2])
        or unseal(reg.encrypted_value).lstrip("@").casefold() != username.casefold()
    ):
        return False
    reg.encrypted_chat = seal(chat)
    reg.confirmed_at = timezone.now()
    reg.save(update_fields=["confirmed_at", "encrypted_chat"])
    return True


@transaction.atomic
def inbound(sender, chat, signup, action, text=""):
    # Ignore unsolicited DM content. Require an explicit command, the registration
    # number, and the very same provider-authenticated private chat as the binding.
    if not re.fullmatch("[1-9][0-9]{0,17}", str(signup)) or not chat:
        return False
    try:
        reg = _lock_registration(sender.owner, int(signup))
    except PermissionDenied:
        return False
    if (
        reg.bot_id != sender.pk
        or not reg.encrypted_chat
        or not secrets.compare_digest(unseal(reg.encrypted_chat), chat)
    ):
        return False
    if action == "stop":
        from .delivery import cancel_pending

        reg.revoked_at = timezone.now()
        reg.encrypted_value = reg.encrypted_chat = ""
        reg.save(update_fields=["revoked_at", "encrypted_value", "encrypted_chat"])
        cancel_pending(Registration.objects.filter(pk=reg.pk))
        return True
    if action != "reply" or not reg.eligible or not 1 <= len(text.strip()) <= 2000 or "\x00" in text:
        return False
    return bool(
        Invitation.objects.filter(registration=reg, replied_at=None).update(
            reply=text.strip(), replied_at=timezone.now()
        )
    )


@csrf_exempt
@require_POST
@sensitive_variables()
def bot_callback(request, pk):
    sender = Sender.objects.filter(
        pk=pk, enabled=True, channel__in=["telegram", "discord"], owner__is_active=True
    ).first()
    if not sender or settings.DEMO_MODE or len(request.body) > 65536:
        return HttpResponse(status=403)
    telegram = sender.channel == "telegram"
    try:
        verification = unseal(sender.verification)
        if telegram:
            secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if not secret or not secrets.compare_digest(secret.encode(), verification.encode()):
                return HttpResponse(status=403)
        else:
            stamp = request.headers["X-Signature-Timestamp"]
            if abs(time.time() - int(stamp)) > 300:
                return HttpResponse(status=401)
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(verification))
            key.verify(
                bytes.fromhex(request.headers["X-Signature-Ed25519"]), stamp.encode() + request.body
            )
        data = json.loads(request.body)
        if telegram:
            msg = data.get("message", {})
            user = msg.get("from", {})
            chat = msg.get("chat", {})
            if (
                chat.get("type") == "private"
                and user.get("id") == chat.get("id")
                and not user.get("is_bot")
            ):
                command = msg.get("text", "").strip()
                if command.startswith("/start "):
                    bind(sender, command[7:].strip(), user.get("username"), str(chat["id"]))
                elif match := re.fullmatch(r"/(stop|reply) #?([0-9]+)(?:\s+(.+))?", command, re.S):
                    inbound(sender, str(chat["id"]), match[2], match[1], match[3] or "")
            return HttpResponse("OK")
        if str(data.get("application_id")) != sender.identity:
            return HttpResponse(status=401)
        if data.get("type") == 1:
            return JsonResponse({"type": 1})
        success = False
        if (
            data.get("type") == 2
            and data.get("context") == 1
            and not data.get("guild_id")
            and not data["user"].get("bot")
        ):
            opts = {o["name"]: o["value"] for o in data["data"].get("options", [])}
            action = data["data"]["name"]
            if action == "bind":
                success = bind(
                    sender, opts.get("code", ""), data["user"]["username"], str(data["channel_id"])
                )
            elif action in ("reply", "stop"):
                success = inbound(
                    sender, str(data["channel_id"]), opts.get("signup", ""), action, opts.get("text", "")
                )
        return JsonResponse(
            {
                "type": 4,
                "data": {
                    "content": "Confirmed. Refresh your signup page."
                    if success
                    else "Unable to verify. Check your signup.",
                    "flags": 64,
                },
            }
        )
    except (InvalidSignature, KeyError, TypeError, ValueError, AttributeError, ValidationError):
        return HttpResponse(status=401)
