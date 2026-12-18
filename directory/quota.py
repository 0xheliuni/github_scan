"""GitHub rate windows shared by the web process and the sync worker."""

import os
from datetime import UTC, datetime, timedelta
from math import ceil

from django.db import transaction
from django.utils import timezone

from signups.services import unseal

from .models import ApiWindow, GitHubAccess, Workspace


class SyncError(Exception):
    """Safe to display. Never include raw responses or credentials."""


class PauseSync(SyncError):
    def __init__(self, message, until=None):
        self.until = until
        super().__init__(message)


def access_for(env):
    role = "web" if env == "GITHUB_PUBLIC_TOKEN" else "worker"
    access, _ = GitHubAccess.objects.get_or_create(role=role)
    if access.environment_set != bool(os.getenv(env)):
        access.environment_set = bool(os.getenv(env))
        access.save(update_fields=["environment_set"])
    return access


def token_for(env):
    access = access_for(env)
    return unseal(access.encrypted) if access.encrypted else os.getenv(env, "")


def number(value):
    s = str(value)
    if s.isascii() and s.isdecimal() and len(s) <= 10:
        return int(s)


def timestamp(value):
    if (n := number(value)) and n < 4102444800:
        return datetime.fromtimestamp(n, UTC)


def key(auth, resource):
    return ("user:" if auth else "ip:") + resource


def guard(auth, resource, reserve):
    window = ApiWindow.objects.filter(pk=key(auth, resource)).first()
    if not window:
        return
    now = timezone.now()
    until = window.blocked_until or now
    if (
        window.resets_at
        and window.remaining is not None
        and window.remaining <= ceil((window.capacity or 0) * reserve / 100)
    ):
        until = max(until, window.resets_at)
    if until > now:
        raise PauseSync(
            f"GitHub {resource} 限流或已达预留额度，请等待 {ceil((until - now).total_seconds())} 秒。",
            until,
        )


@transaction.atomic
def record(auth, resource, headers, blocked=None):
    left = number(headers.get("X-RateLimit-Remaining"))
    capacity = number(headers.get("X-RateLimit-Limit"))
    reset = timestamp(headers.get("X-RateLimit-Reset"))
    if left is None and not blocked:
        return
    row, _ = ApiWindow.objects.select_for_update().get_or_create(pk=key(auth, resource))
    if left is not None and left <= 10**8 and (not row.resets_at or reset and reset >= row.resets_at):
        if row.resets_at and reset == row.resets_at and row.remaining is not None:
            left = min(left, row.remaining)
        row.remaining = left
        row.capacity = capacity if capacity and capacity <= 10**8 else None
        row.resets_at = reset or timezone.now() + timedelta(minutes=1)
    if blocked and (not row.blocked_until or blocked > row.blocked_until):
        row.blocked_until = blocked
    row.save()


def observe(auth, resource, response):
    code, h = response.status_code, response.headers
    if code == 401:
        raise PauseSync("GitHub 认证失败，请在系统设置检查凭据。")
    limited = code == 429 or (code >= 400 and "Retry-After" in h)
    if code == 403:
        limited = (
            limited
            or h.get("X-RateLimit-Remaining") == "0"
            or b"rate limit" in response.content[:1024].lower()
        )
        if not limited:
            raise PauseSync("GitHub 拒绝访问，请核对权限。")
    until = None
    if limited or h.get("X-RateLimit-Remaining") == "0":
        now = timezone.now()
        reset = timestamp(h.get("X-RateLimit-Reset")) if h.get("X-RateLimit-Remaining") == "0" else None
        wait = number(h.get("Retry-After"))
        until = max(
            reset or now, now + timedelta(seconds=max(1, wait or (1 if reset and reset > now else 60)))
        )
        seconds = ceil((until - now).total_seconds())
    record(auth, resource, h, until)
    if limited:
        raise PauseSync(f"GitHub {resource} 限流，请至少等待 {seconds} 秒。", until)


def probe(client, role):
    from .sync import API

    try:
        reply = client.get(API + "/rate_limit", allow_redirects=False, timeout=(3, 8))
        if reply.status_code != 200:
            raise ValueError
        data = reply.json()["resources"]
        for resource in ("core", "search"):
            row = data[resource]
            if not timestamp(row["reset"]) or number(row["remaining"]) is None:
                raise ValueError
            record(
                "Authorization" in client.headers,
                resource,
                {"X-RateLimit-" + k.title(): str(row[k]) for k in ["limit", "remaining", "reset"]},
            )
        result = "连接成功 · 已读取 Core 和 Search 额度"
    except Exception:
        result = "连接失败，请检查网络、令牌有效期及权限。"
    GitHubAccess.objects.filter(pk=role).update(checked_at=timezone.now(), result=result, probe=False)
    return result


def heartbeat():
    from .sync import _GitHub

    Workspace.current()
    Workspace.objects.filter(pk=1).update(heartbeat=timezone.now())
    if access_for("GITHUB_TOKEN").probe:
        with _GitHub() as client:
            probe(client, "worker")
