"""Synchronize public project metadata and queue project community links for review."""

import base64
import hashlib
import os
import re
import time
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from itertools import zip_longest
from urllib.parse import urlsplit

import requests
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.utils.dateparse import parse_datetime
from markdown_it import MarkdownIt

from .models import CommunityLink, Project, Snapshot

API = "https://api.github.com"
REPO = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/(?!\.{1,2}$)[a-zA-Z0-9_.-]{1,100}")
TOPIC = re.compile(r"[a-z0-9][a-z0-9-]{0,49}")
DEFAULT_TOPICS = ("developer-tools", "machine-learning")
HTTPS = URLValidator(schemes=["https"])


class SyncError(Exception):
    """Safe to display to operators. Never include raw GitHub responses."""


class _PauseSync(SyncError):
    """Stop the whole run rather than retry every repository on a quota error."""


class _GitHub(requests.Session):
    def __init__(self):
        super().__init__()
        self.headers.update(
            {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2026-03-10",
                "User-Agent": "github-scan-project-directory",
            }
        )
        if token := os.getenv("GITHUB_TOKEN"):
            self.headers["Authorization"] = f"Bearer {token}"
        self.exhausted = {}

    def fetch(self, path, *, params=None, etag="", redirected=False):
        resource = "search" if path.startswith("/search/") else "core"
        if resource in self.exhausted:
            raise _PauseSync(self.exhausted[resource])
        for attempt in range(4):
            try:
                response = self.get(
                    API + path,
                    params=params,
                    allow_redirects=False,
                    timeout=(3, 8),
                    headers={"If-None-Match": etag} if etag else {},
                )
            except requests.RequestException:
                if attempt == 3:
                    raise SyncError("连接 GitHub 失败，请稍后重试。") from None
            else:
                code, headers = response.status_code, response.headers
                if headers.get("X-RateLimit-Remaining") == "0":
                    reset = headers.get("X-RateLimit-Reset", "")
                    wait = max(1, int(reset) - int(time.time())) if reset.isdigit() else 60
                    self.exhausted[resource] = f"GitHub {resource} 额度耗尽，请在 {wait} 秒后重试。"
                if code in (403, 429) or (code >= 400 and "Retry-After" in headers):
                    if resource in self.exhausted:
                        raise _PauseSync(self.exhausted[resource])
                    wait = headers.get("Retry-After", "60")
                    raise _PauseSync(f"GitHub 限流或访问受限，请检查权限，至少等待 {wait} 秒。")
                if code == 401:
                    raise _PauseSync("GitHub 认证失败，请检查 GITHUB_TOKEN 配置。")
                if code in (301, 302, 307, 308) and not redirected:
                    # Renamed repositories can redirect to their canonical numeric ID.
                    target = headers.get("Location", "")
                    if re.fullmatch(r"https://api\.github\.com/repositories/\d+(?:/readme)?", target):
                        return self.fetch(target[len(API) :], etag=etag, redirected=True)
                if code in (200, 404) or (code == 304 and etag):
                    return response
                if code < 500 or attempt == 3:
                    raise SyncError(f"GitHub 请求失败（HTTP {code}）。")
            time.sleep(2**attempt)


def _json(response):
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise SyncError("GitHub 返回了无效的项目数据。")
    return data


class _Anchors(HTMLParser):
    """Only read href values, never load linked pages, execute HTML or fetch images."""

    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.urls.append(dict(attrs).get("href") or "")


# Strict allowlist: no ambiguous personal profiles, individual handles or mailto URLs.
_CHANNELS = (
    ("discord", "community", r"(?:discord\.gg/|discord\.com/invite/)[\w-]+"),
    ("slack", "community", r"(?:join\.slack\.com/t/[\w-]+/shared_invite/[\w-]+|[\w-]+\.slack\.com)"),
    ("matrix", "community", r"matrix\.to/#/[#!][\w.+-]+:[\w.-]+"),
    ("telegram", "community", r"t\.me/(?:joinchat/|\+)[\w-]+"),
    ("zulip", "community", r"[\w-]+\.zulipchat\.com"),
    ("discourse", "forum", r"[\w-]+\.discourse\.group"),
    ("reddit", "forum", r"(?:www\.)?reddit\.com/r/\w+"),
    ("linkedin", "social_profile", r"(?:www\.)?linkedin\.com/company/[\w-]+"),
)


def extract_candidates(markdown, full_name):
    """Return {canonical_url: (platform, kind)}. All results require human review."""
    links = _Anchors()
    for block in MarkdownIt("commonmark").parse(markdown):
        if block.type == "html_block":
            links.feed(block.content)
        for child in block.children or ():
            if child.type == "link_open":
                links.urls.append(child.attrGet("href") or "")
            elif child.type == "html_inline":
                links.feed(child.content)

    results = {}
    for url in links.urls:
        if len(url) > 500 or not url.isascii() or any(c.isspace() for c in url):
            continue
        try:
            page = urlsplit(url)
        except ValueError:
            continue
        if page.scheme != "https":
            continue
        name = page.netloc.lower() + page.path.rstrip("/")
        if page.netloc.lower() == "matrix.to":
            name += "/#" + page.fragment
        if name.lower() == f"github.com/{full_name}/discussions".lower():
            results[f"https://github.com/{full_name}/discussions"] = ("discussions", "forum")
        else:
            for platform, kind, pattern in _CHANNELS:
                if re.fullmatch(pattern, name, re.ASCII):
                    results["https://" + name] = (platform, kind)
                    break
    return results


def _readme(client, project):
    response = client.fetch(f"/repos/{project.full_name}/readme", etag=project.readme_etag)
    if response.status_code == 304:
        return 0
    content, digest = b"", ""
    if response.status_code == 200:
        payload = _json(response)
        try:
            if payload["encoding"] != "base64" or len(payload["content"]) > 1_500_000:
                raise ValueError
            content = base64.b64decode("".join(payload["content"].split()), validate=True)
            if len(content) > 1_048_576 or len(content) != payload.get("size", len(content)):
                raise ValueError
        except (KeyError, TypeError, AttributeError, ValueError):
            raise SyncError("README 过大、格式错误或不完整，保留上次审核结果。") from None
        digest = hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()
    candidates = extract_candidates(content.decode("utf-8", "replace"), project.full_name)
    if len(candidates) > 100:
        raise SyncError("README 中的候选链接过多，请人工复核。")
    source = f"https://github.com/{project.full_name}#readme"
    added = 0
    with transaction.atomic():
        current = Project.objects.select_for_update().get(pk=project.pk)
        if current.synced_at != project.synced_at:
            return 0  # A newer sync superseded this request.
        existing = CommunityLink.objects.filter(project=project, source_kind="readme")
        existing.exclude(url__in=list(candidates)).filter(status__in=("pending", "approved")).update(
            status="stale",
            checked_at=None,
            updated_at=datetime.now(UTC),
        )
        for url, (platform, kind) in candidates.items():
            link, created = CommunityLink.objects.get_or_create(
                project=project,
                url=url,
                defaults={
                    "platform": platform,
                    "kind": kind,
                    "source_url": source,
                    "source_kind": "readme",
                    "status": "pending",
                },
            )
            if created:
                added += 1
            elif link.source_kind == "readme":
                if link.status == "stale":
                    existing.filter(pk=link.pk, status="stale").update(
                        status="pending",
                        checked_at=None,
                        updated_at=datetime.now(UTC),
                    )
                if link.source_url != source:
                    existing.filter(pk=link.pk).update(source_url=source)
        project.readme_sha = digest
        tag = response.headers.get("ETag", "")
        project.readme_etag = tag if digest and len(tag) <= 250 else ""
        project.save(update_fields=["readme_sha", "readme_etag"])
    return added


def _eligible(data):
    owner, _, repo = (data.get("full_name") or "").partition("/")
    if owner.casefold() == repo.casefold() and data.get("owner", {}).get("type") == "User":
        return False  # User profile README, not project documentation.
    return (
        data.get("private") is False
        and data.get("visibility", "public") == "public"
        and not any(data.get(k) for k in ("archived", "disabled", "fork"))
    )


def _metadata(client, full_name, expected_id=None):
    if not isinstance(full_name, str) or not REPO.fullmatch(full_name):
        raise SyncError("请使用 owner/repository 格式的仓库名。")
    response = client.fetch(f"/repos/{full_name}")
    data = {} if response.status_code == 404 else _json(response)
    if not _eligible(data):
        if response.status_code == 404 or "private" in data:
            Project.objects.filter(full_name__iexact=full_name, sample=False).update(active=False)
        raise SyncError("未找到可同步的公开、未归档且非 Fork 的项目。")
    try:
        repo_id, name = int(data["id"]), data["full_name"]
        stars, forks = int(data["stargazers_count"]), int(data["forks_count"])
        if (
            not REPO.fullmatch(name)
            or repo_id < 1
            or min(stars, forks) < 0
            or max(repo_id, stars, forks) >= 2**63
        ):
            raise ValueError
        pushed = parse_datetime(data["pushed_at"]) if data.get("pushed_at") else None
    except (KeyError, ValueError, TypeError):
        raise SyncError("GitHub 项目数据不完整，跳过本次采样。") from None
    if expected_id is not None and repo_id != expected_id:
        Project.objects.filter(pk=expected_id, full_name__iexact=full_name, sample=False).update(
            active=False
        )
        raise SyncError("仓库名称已被其他项目使用，请确认后重新添加。")
    home = data.get("homepage") or ""
    try:
        HTTPS(home)
        if urlsplit(home).username is not None:
            home = ""
    except (ValidationError, ValueError):
        home = ""
    now = datetime.now(UTC)
    with transaction.atomic():
        if Project.objects.filter(pk=repo_id, sample=True).exists():
            raise SyncError("编号与示例数据冲突，请切换到正式数据库。")
        project, _ = Project.objects.update_or_create(
            pk=repo_id,
            defaults={
                "full_name": name,
                "description": (data.get("description") or "").replace("\0", ""),
                "homepage": home if len(home) <= 500 else "",
                "language": (data.get("language") or "")[:80],
                "topics": data.get("topics") or [],
                "stars": stars,
                "forks": forks,
                "pushed_at": pushed,
                "active": True,
                "synced_at": now,
            },
        )
        Snapshot.objects.update_or_create(
            project=project,
            day=now.date(),
            defaults={
                "stars": stars,
                "forks": forks,
            },
        )
    return project


def sync_project(full_name: str) -> Project:
    """Refresh one explicitly selected public repository and its README."""
    with _GitHub() as client:
        project = _metadata(client, full_name)
        _readme(client, project)
        return project


def _search(client, topic, min_stars, since):
    query = f"topic:{topic} stars:>={min_stars} archived:false is:public pushed:>={since}"
    for page in range(1, 11):
        result = _json(
            client.fetch(
                "/search/repositories",
                params={
                    "q": query,
                    "per_page": 100,
                    "page": page,
                    "sort": "stars",
                    "order": "desc",
                },
            )
        )
        if result.get("incomplete_results") or not isinstance(result.get("items"), list):
            raise SyncError("搜索结果不完整，保留上次项目清单。")
        for item in result["items"]:
            if _eligible(item) and item.get("id") and item.get("full_name"):
                yield item["id"], item["full_name"]
        if len(result["items"]) < 100:
            break


def _discover(client, topics, limit, min_stars, days):
    topics = list(dict.fromkeys(topics or DEFAULT_TOPICS))
    if not (1 <= limit <= 1000 and 1 <= days <= 3650 and min_stars >= 0):
        raise SyncError("数量应为 1–1000，活跃天数为 1–3650，Stars 下限至少为 0。")
    if len(topics) > 10 or any(not TOPIC.fullmatch(topic) for topic in topics):
        raise SyncError("请填写最多 10 个主题，仅使用小写字母、数字和连字符。")
    since = datetime.now(UTC).date() - timedelta(days=days)
    streams = [_search(client, topic, min_stars, since) for topic in topics]
    # Finish discovery before touching the database; draw evenly from each topic.
    selected = {}
    for row in zip_longest(*streams):
        for pair in row:
            if pair:
                selected.setdefault(*pair)
            if len(selected) >= limit:
                return selected.items()
    return selected.items()


def sync_projects(topics=(), limit=100, min_stars=1000, days=90, *, refresh=False, readmes=False):
    """Run discovery, or resample existing projects with refresh=True. Times are UTC."""
    summary = {"synced": 0, "candidates": 0, "errors": []}
    with _GitHub() as client:
        if refresh:
            targets = list(
                Project.objects.filter(active=True, sample=False)
                .order_by("pk")
                .values_list("id", "full_name")
            )
        else:
            targets = _discover(client, topics, limit, min_stars, days)
        for repo_id, name in targets:
            try:
                project = _metadata(client, name, repo_id)
                summary["synced"] += 1
                if not refresh or readmes:
                    summary["candidates"] += _readme(client, project)
            except SyncError as exc:
                summary["errors"].append(f"{name}: {exc}")
                if isinstance(exc, _PauseSync):
                    break
    return summary
