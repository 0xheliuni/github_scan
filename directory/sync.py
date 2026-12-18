"""Synchronize public project metadata and queue project community links for review."""

import base64
import hashlib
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

from . import evidence
from .models import CommunityLink, Project, Snapshot
from .quota import PauseSync as _PauseSync
from .quota import SyncError, guard, observe, token_for

API = "https://api.github.com"
REPO = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/(?!\.{1,2}$)[a-zA-Z0-9_.-]{1,100}")
TOPIC = re.compile(r"[a-z0-9][a-z0-9-]{0,49}")
DEFAULT_TOPICS = ("developer-tools", "machine-learning")
HTTPS = URLValidator(schemes=["https"])


class UnavailableProject(SyncError):
    """A search hit is no longer eligible. Do not retry it in this search window."""


class _GitHub(requests.Session):
    attempts = 4
    timeout = (3, 8)
    token_env = "GITHUB_TOKEN"

    def __init__(self):
        super().__init__()
        self.headers.update(
            {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2026-03-10",
                "User-Agent": "github-scan-project-directory",
            }
        )
        if token := token_for(self.token_env):
            self.headers["Authorization"] = f"Bearer {token}"
        self.reserve = 0
        self.usage = {"core": 0, "search": 0}

    def fetch(self, path, *, params=None, etag="", redirected=False):
        resource = "search" if path.startswith("/search/") else "core"
        auth = "Authorization" in self.headers
        for attempt in range(self.attempts):
            guard(auth, resource, self.reserve)
            self.usage[resource] += 1
            try:
                response = self.get(
                    API + path,
                    params=params,
                    allow_redirects=False,
                    timeout=self.timeout,
                    headers={"If-None-Match": etag} if etag else {},
                )
            except requests.RequestException:
                if attempt + 1 == self.attempts:
                    raise SyncError("连接 GitHub 失败，请稍后重试。") from None
            else:
                code, headers = response.status_code, response.headers
                observe(auth, resource, response)
                if code in (301, 302, 307, 308) and not redirected:
                    # Renamed repositories can redirect to their canonical numeric ID.
                    target = headers.get("Location", "")
                    if re.fullmatch(r"https://api\.github\.com/repositories/\d+(?:/readme)?", target):
                        return self.fetch(target[len(API) :], etag=etag, redirected=True)
                if code == 204 and path.endswith("/contributors"):
                    return response
                if code in (200, 404) or (code == 304 and etag):
                    return response
                if code < 500 or attempt + 1 == self.attempts:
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
    """Read link destinations and labels, never load linked pages, execute HTML or fetch images."""

    def __init__(self):
        super().__init__()
        self.links = []
        self.active = False

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append([dict(attrs).get("href") or "", ""])
            self.active = True
        elif tag == "img":
            self.handle_data(dict(attrs).get("alt") or "")

    def handle_data(self, data):
        if self.active:
            self.links[-1][1] = (self.links[-1][1] + data)[:120]

    def handle_endtag(self, tag):
        if tag == "a":
            self.active = False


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


def markdown_links(markdown, *, prose=None, contexts=None):
    links = _Anchors()
    for block in MarkdownIt("commonmark").parse(markdown):
        start = len(links.links)
        if block.type == "html_block":
            links.feed(block.content)
        line = []
        for child in block.children or ():
            if (prose is not None or contexts is not None) and child.type == "text":
                line.append(child.content)
            if child.type == "link_open":
                links.handle_starttag("a", child.attrs.items())
            elif child.type == "link_close":
                links.handle_endtag("a")
            elif child.type in ("text", "image"):
                links.handle_data(child.content)
            elif child.type == "html_inline":
                links.feed(child.content)
        if line and prose is not None:
            prose.append(" ".join(line))
        if contexts is not None:
            for url, label in links.links[start:]:
                contexts[url] = evidence.snippet(" ".join(line) or label)
    return links.links


def extract_candidates(markdown, full_name):
    """Return {canonical_url: (platform, kind)}. All results require human review."""
    return community_candidates(markdown_links(markdown), full_name)


def community_candidates(links, full_name):
    results = {}
    for url, _ in links:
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


def readme_bytes(response):
    payload = _json(response)
    try:
        if payload["encoding"] != "base64" or len(payload["content"]) > 1_500_000:
            raise ValueError
        content = base64.b64decode("".join(payload["content"].split()), validate=True)
        if len(content) > 1_048_576 or len(content) != payload.get("size", len(content)):
            raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError):
        raise SyncError("README 过大、格式错误或不完整，保留上次审核结果。") from None
    return content


def _readme(client, project):
    response = client.fetch(
        f"/repos/{project.full_name}/readme", etag=project.readme_etag if project.sources_at else ""
    )
    now = datetime.now(UTC)
    if response.status_code == 304:
        Project.objects.filter(pk=project.pk, synced_at=project.synced_at).update(sources_at=now)
        CommunityLink.objects.filter(
            project=project, source_kind="readme", missing=False, source_sha=project.readme_sha
        ).update(evidence_at=now)
        return 0
    content, digest = b"", ""
    if response.status_code == 200:
        content = readme_bytes(response)
        digest = hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()
    contexts = {}
    links = markdown_links(content.decode("utf-8", "replace"), contexts=contexts)
    candidates = community_candidates(links, project.full_name)
    excerpts = {}
    for raw, label in links:
        for url in community_candidates([(raw, label)], project.full_name):
            excerpts.setdefault(url, contexts.get(raw, ""))
    if project.discussions is False:
        candidates.pop(project.github + "/discussions", None)
    if len(candidates) > 100:
        raise SyncError("README 中的候选链接过多，请人工复核。")
    source = f"https://github.com/{project.full_name}#readme"
    added = 0
    with transaction.atomic():
        current = Project.objects.select_for_update().get(pk=project.pk)
        if current.synced_at != project.synced_at:
            return 0  # A newer sync superseded this request.
        existing = CommunityLink.objects.filter(project=project, source_kind="readme")
        for link in existing.select_for_update().exclude(url__in=list(candidates)).filter(missing=False):
            evidence.stale(link, "README 不再包含该入口", True)
        for url, (platform, kind) in candidates.items():
            link, created = CommunityLink.objects.select_for_update().get_or_create(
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
            if link.source_kind == "readme":
                excerpt = excerpts.get(url, "")
                changed = bool(link.source_sha and link.excerpt != excerpt)
                if changed:
                    link.previous_excerpt = link.excerpt
                link.source_sha, link.source_url, link.excerpt = digest, source, excerpt
                link.evidence_at = now
                if link.missing and link.status == "stale":
                    link.status = "pending"
                link.missing = False
                if changed and link.status == "approved":
                    evidence.stale(link, "README 联系说明发生变化", False)
                else:
                    link.save()
        project.readme_sha = digest
        tag = response.headers.get("ETag", "")
        project.readme_etag = tag if digest and len(tag) <= 250 else ""
        project.sources_at = now
        project.save(update_fields=["readme_sha", "readme_etag", "sources_at"])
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
            raise UnavailableProject("未找到可同步的公开、未归档且非 Fork 的项目。")
        raise SyncError("GitHub 项目数据不完整，无法核实公开状态。")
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
        raise UnavailableProject("仓库名称已被其他项目使用，请确认后重新添加。")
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
        previous = Project.objects.select_for_update().filter(pk=repo_id).first()
        project, created = Project.objects.update_or_create(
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
                "discussions": data.get("has_discussions")
                if isinstance(data.get("has_discussions"), bool)
                else None,
            },
        )
        if created:
            project.discovered_at = now
            project.save(update_fields=["discovered_at"])
        Project.objects.filter(sample=True, active=True, full_name__iexact=name).update(active=False)
        if previous and previous.full_name != name:
            project.readme_etag = ""
            project.sources_at = None
            project.save(update_fields=["readme_etag", "sources_at"])
            for link in project.links.select_for_update().filter(source_kind="readme", missing=False):
                evidence.stale(link, "仓库已改名，等待重新核对来源", True)
        if project.discussions is not None:
            evidence.discussions(project)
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
