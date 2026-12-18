"""Read-only, on-demand exploration of a public project's contributors."""

import hashlib
import re
import time
from functools import wraps
from urllib.parse import unquote, urlsplit

from django.core.cache import cache
from django.core.exceptions import ValidationError
from markdown_it import MarkdownIt

from .models import PLATFORMS
from .regions import location_label
from .sync import (
    HTTPS,
    REPO,
    SyncError,
    _Anchors,
    _GitHub,
    _json,
    _PauseSync,
    community_candidates,
    markdown_links,
    readme_bytes,
)

LOGIN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}")
EMAIL = re.compile(r"[^\s<>\[\]()]+@[^\s<>\[\]()]+\.[^\s<>\[\]()]+")
CONTACT = re.compile(
    r"\b(contact(?: me| us)?|reach out|get in touch|work with me|let['’]s talk|"
    r"book a (?:call|meeting)|office hours|connect with me)\b|联系|预约|与我交流",
    re.IGNORECASE,
)
PREFERENCE = re.compile(
    r"\b(no dms?|dms? (?:are )?(?:open|closed)|do not (?:contact|email)|please (?:use|ask)|"
    r"connect with me|reach me|open to|talk to me|contact me|office hours|get in touch)\b|"
    r"勿扰|请勿|联系我|欢迎交流|欢迎合作",
    re.IGNORECASE,
)
PLAIN_URL = re.compile(r"https://[^\s<>\[\]()]+")


def contact_restriction(profile, readme):
    # Match an explicit standalone instruction, not a translated paraphrase or quoted example.
    for line in (profile.get("bio", ""), *readme.get("preferences", ())):
        if re.match(
            r"^(?:please )?do not contact me[.!。\s]*$|^请勿联系我[。！]*$", line.strip(), re.IGNORECASE
        ):
            return "all"
    for line in (profile.get("bio", ""), *readme.get("preferences", ())):
        if re.match(
            r"^(?:no dms?(?: please)?|dms? (?:are )?closed|请勿私信)(?:[.!。！]|$)",
            line.strip(),
            re.IGNORECASE,
        ):
            return "dm"
    return ""


NETWORKS = {
    "linkedin.com": "LinkedIn",
    "x.com": "X",
    "twitter.com": "X",
    "bsky.app": "Bluesky",
    "mastodon.social": "Mastodon",
    "fosstodon.org": "Mastodon",
    "t.me": "Telegram",
    "instagram.com": "Instagram",
    "threads.net": "Threads",
    "threads.com": "Threads",
    "facebook.com": "Facebook",
    "weibo.com": "微博",
    "reddit.com": "Reddit",
    "tiktok.com": "TikTok",
    "twitch.tv": "Twitch",
    "dev.to": "DEV",
    "youtube.com": "YouTube",
    "linktr.ee": "Linktree",
    "medium.com": "Medium",
    "cal.com": "Cal.com",
    "calendly.com": "Calendly",
    "discord.gg": "Discord",
    "matrix.to": "Matrix",
    "discord.com": "Discord",
    "zhihu.com": "知乎",
}

# Profile paths, not posts, share buttons, company pages or group invitations.
ACCOUNT_PATHS = {
    "LinkedIn": r"in/[\w%-]+",
    "X": r"[a-zA-Z0-9_]{1,15}",
    "Bluesky": r"profile/[\w.:-]+",
    "Mastodon": r"@[\w.-]+",
    "Telegram": r"[a-zA-Z][a-zA-Z0-9_]{3,31}",
    "Instagram": r"[\w.]+",
    "Threads": r"@[\w.]+",
    "TikTok": r"@[\w.]+",
    "Facebook": r"[\w.]+",
    "Twitch": r"[\w-]+",
    "Reddit": r"(?:user|u)/[\w-]+",
    "微博": r"(?:u/)?[\w-]+",
    "DEV": r"[\w-]+",
    "YouTube": r"(?:@|channel/|user/)[\w.-]+",
    "Linktree": r"[\w.-]+",
    "Medium": r"@[\w.-]+",
    "Cal.com": r"[\w.-]+(?:/[\w.-]+)?",
    "Calendly": r"[\w.-]+(?:/[\w.-]+)?",
    "Discord": r"users/[0-9]{15,21}",
    "Matrix": r"#/@[\w.+-]+:[\w.-]+",
    "知乎": r"people/[\w-]+",
}
SELF = re.compile(
    r"\b(?:(?:contact|reach|follow|find|connect with|message|dm) me|my (?:socials?|twitter|"
    r"linkedin|telegram|bluesky|mastodon|instagram|discord|x|profile))\b|联系我|关注我|我的(?:社交|微博|账号|主页)",
    re.IGNORECASE,
)
SHARED = re.compile(
    r"\b(?:our|team|sponsors?|community|join us|contact us|follow us|support us|share|example|"
    r"shoutout|thanks|powered by|do not|don['’]t|not me|our channel|group|join)\b|团队|鸣谢|赞助|示例|加入群聊|联系我们|社区|分享|请勿|不要联系|交流群",
    re.IGNORECASE,
)


def account_url(url):
    """Canonical account URL for an already validated public link, or an empty string."""
    parts = urlsplit(url)
    host = parts.hostname.removeprefix("www.")
    network = NETWORKS.get(host)
    path = parts.path.strip("/")
    if host == "matrix.to" and not path:
        path = "#" + parts.fragment
    if (
        network not in ACCOUNT_PATHS
        or any(part in (".", "..") for part in path.split("/"))
        or host == "discord.gg"
        or not re.fullmatch(ACCOUNT_PATHS[network], path, re.ASCII)
        or path.lower()
        in {
            "home",
            "share",
            "intent",
            "login",
            "explore",
            "search",
            "joinchat",
            "help",
            "about",
            "settings",
            "groups",
            "reel",
            "i",
        }
        or (network == "Telegram" and path.lower().endswith("bot"))
    ):
        return ""
    # Discard tracking parameters; do not guess handles or visit external profiles.
    if network == "X":
        host, path = "x.com", path.lower()
    return f"https://{host}/{path}"


def social_account(value, source):
    url = public_url(value)
    if url and (account := account_url(url)):
        return entry(account, source)
    return None


def is_contact(item):
    # A blog, project group, company page or share button is not a personal contact method.
    if item["host"] in NETWORKS:
        return bool(account_url(item["url"]))
    if item["host"] == "github.com" or community_candidates([(item["url"], "")], ""):
        return False
    return item["priority"] or item["source"] == "社交链接"


def contact_lines(markdown):
    """Preserve attribution boundaries between table rows, bullets and soft line breaks."""
    quoted = 0
    for block in MarkdownIt("commonmark").parse(markdown):
        if block.type == "blockquote_open":
            quoted += 1
        elif block.type == "blockquote_close":
            quoted -= 1
        if quoted or block.type != "inline":
            continue
        words, urls = [], []
        anchors = _Anchors()
        for item in block.children or ():
            if item.type == "text":
                words.append(item.content)
            elif item.type == "link_open":
                urls.append(item.attrGet("href") or "")
            elif item.type == "html_inline" and item.content.lower().startswith("<a "):
                anchors.feed(item.content)
                urls.extend(url for url, _ in anchors.links)
                anchors.links.clear()
            elif item.type in ("softbreak", "hardbreak"):
                yield " ".join(words), urls
                words, urls = [], []
        yield " ".join(words), urls


def project_socials(markdown, login, *, first_person=False):
    """A repo's ownership or an author's PR alone is not evidence of a social identity."""
    if "https://" not in markdown:
        return []
    results = []
    for line, urls in contact_lines(markdown):
        if len(line) > 600 or len(urls) > 20:
            continue
        urls.extend(url.rstrip(".,;。!，|：") for url in PLAIN_URL.findall(line))
        plain = PLAIN_URL.sub("", line)
        if SHARED.search(plain):
            continue
        identities = {
            u.lower() for u in re.findall(r"(?<![\w@])@([\w-]{1,39})(?![\w-])", plain, re.ASCII)
        }
        for url in urls:
            match = re.fullmatch(
                r"https://(?:www\.)?github\.com/([a-z0-9-]{1,39})/?", url, re.IGNORECASE
            )
            if match:
                identities.add(match[1].lower())
        if identities:
            if identities != {login.lower()}:
                continue
        elif not first_person or not SELF.search(plain):
            continue
        for url in urls:
            if item := social_account(url, "项目署名" if identities else "第一人称说明"):
                results.append(item)
        if len(results) >= 16:
            break
    return unique_links(results)


def text(value, length=250):
    if not isinstance(value, str):
        return ""
    return EMAIL.sub("[邮箱见原文]", value.replace("\0", ""))[:length]


def public_url(value):
    """Validate an outbound link for display only. Never request it from the server."""
    if not isinstance(value, str) or not value or len(value) > 500:
        return ""
    value = value.strip()
    if not value.startswith("https://") or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return ""
    try:
        HTTPS(value)
        parts = urlsplit(value)
        host = parts.hostname or ""
        if (
            parts.username is not None
            or parts.port not in (None, 443)
            or not host.isascii()
            or not re.search(r"\.[a-z]{2,}$", host)
            or host.endswith((".local", ".internal", ".localhost"))
            or EMAIL.search(unquote(parts.path + parts.query + parts.fragment).replace("/@", "/"))
            or re.search(r"(?i)(token|password|signature|api_key)=", parts.query)
        ):
            return ""
    except (ValidationError, ValueError):
        return ""
    return value


def project_channel(host, path, label):
    # Project sites often use branded redirects instead of canonical invitation URLs.
    # Display these as unverified candidates only; never add them to the review/export tables.
    if host in NETWORKS or host == "github.com":
        return ""
    keywords = {
        "discord": "Discord",
        "slack": "Slack",
        "community": "项目社区",
        "discuss": "讨论区",
        "forum": "论坛",
        "forums": "论坛",
        "chat": "聊天室",
    }
    for part in (host.split(".")[0], path.strip("/").lower(), label.strip().lower()):
        if part in keywords:
            return keywords[part]
    return ""


def entry(value, source, label="", *, personal=True):
    url = public_url(value)
    if not url:
        return None
    parts = urlsplit(url)
    host = parts.hostname.removeprefix("www.")
    platform = NETWORKS.get(host, "") if personal else ""
    contact = CONTACT.search(label) or re.search(
        r"/(contact(?:-us|-me)?|office-hours)/?$", parts.path, re.IGNORECASE
    )
    if not personal:
        title = project_channel(host, parts.path, label)
        if not title and contact and host not in NETWORKS and host != "github.com":
            title = "联系说明"
        if not title:
            return None
    elif contact:
        title = "联系说明"
    elif platform in ("Calendly", "Cal.com"):
        title = "预约 · " + platform
    elif source == "README" and not platform:
        return None
    else:
        title = platform or ("个人网站" if source == "主页" else "社交主页")
    return {
        "title": title,
        "source": source,
        "url": url,
        "host": host,
        "handle": parts.path.strip("/") if platform else "",
        "priority": bool(contact or title.startswith("预约")),
    }


def unique_links(links):
    found = {}
    for item in links:
        if item:
            key = link_key(item)
            if key not in found or item["priority"]:
                found[key] = item
    return sorted(found.values(), key=lambda item: not item["priority"])[:16]


def link_key(item):
    return account_url(item["url"]) or item["url"].rstrip("/")


def readme_details(content, name, personal, login="", first_person=False):
    # Parse prose and anchors, never render arbitrary HTML or load linked pages.
    prose = []
    markdown = content.decode("utf-8", "replace")
    links = markdown_links(markdown, prose=prose)
    # GitHub also renders bare URLs in prose. Ignore code blocks and image sources.
    for paragraph in prose:
        for url in PLAIN_URL.findall(paragraph):
            links.append((url.rstrip(".,;。"), ""))
    results = []
    if not personal:
        for url, (platform, _) in community_candidates(links, name).items():
            if public_url(url):
                results.append(
                    {
                        "title": PLATFORMS[platform],
                        "source": "README",
                        "url": url,
                        "host": urlsplit(url).hostname,
                        "priority": False,
                    }
                )
    results.extend(entry(url, "README", label, personal=personal) for url, label in links)
    return {
        "links": unique_links(results),
        "socials": project_socials(markdown, login, first_person=first_person) if login else [],
        "preferences": [
            text(line, 200) for line in prose if len(line) <= 200 and PREFERENCE.search(line)
        ][:3]
        if personal
        else [],
        "mail_hint": personal
        and (
            any(
                url.lower().startswith("mailto:") and public_mail(unquote(url[7:]).partition("?")[0])
                for url, _ in links
            )
            or any(has_mail(line) for line in prose)
        ),
    }


def has_mail(line):
    return "@" in line and len(line) <= 1000 and any(public_mail(a) for a in EMAIL.findall(line))


def public_mail(value):
    return (
        isinstance(value, str)
        and len(value) <= 254
        and value.count("@") == 1
        and "/" not in value
        and bool(EMAIL.fullmatch(value))
        and not re.search(r"no[-_.]?reply", value, re.IGNORECASE)
    )


def cached(fn):
    """Cache small, projected public results only, never raw profiles, tokens or errors."""

    def key(args):
        digest = hashlib.sha256(repr(args).encode()).hexdigest()
        return f"atlas:people:{fn.__name__}:{digest}"

    @wraps(fn)
    def wrapper(self, *args):
        return cache.get_or_set(key(args), lambda: fn(self, *args), 600)

    wrapper.peek = lambda *args: cache.get(key(args))
    return wrapper


def records(data):
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise SyncError("GitHub 返回的列表格式异常，请稍后重试。")
    return data


def number(value):
    return value if type(value) is int and 0 <= value < 2**63 else 0


def is_public(data):
    return (
        data.get("private") is False
        and data.get("visibility", "public") == "public"
        and not data.get("disabled")
    )


class Explorer(_GitHub):
    # Don't put the background sync worker's credential or a signup OAuth token in the web client.
    token_env = "GITHUB_PUBLIC_TOKEN"
    attempts = 1
    timeout = (3, 5)

    def fetch(self, path, **kwargs):
        key = "atlas:pause:" + ("search" if path.startswith("/search/") else "core")
        if reason := cache.get(key):
            raise _PauseSync(reason)
        try:
            response = super().fetch(path, **kwargs)
        except _PauseSync as exc:
            if not self.reserve:
                cache.set(key, str(exc), 60)
            raise
        if not path.startswith("/search/"):
            left = response.headers.get("X-RateLimit-Remaining", "")
            limit = response.headers.get("X-RateLimit-Limit", "")
            reset = response.headers.get("X-RateLimit-Reset", "")
            if all(val.isdecimal() for val in (left, limit, reset)):
                ttl = max(1, int(reset) - int(time.time()))
                cache.set("atlas:core-quota", f"{left} / {limit}", ttl)
        return response

    def listing(self, path, **params):
        response = self.fetch(path, params=params)
        if response.status_code == 204:
            return [], False
        if response.status_code == 404:
            raise SyncError("GitHub 上未找到此公开列表，请核对来源或重新同步项目。")
        try:
            return records(response.json()), "next" in response.links
        except ValueError:
            raise SyncError("GitHub 列表暂不可用。") from None

    @cached
    def public_repo(self, name):
        if not REPO.fullmatch(name):
            raise SyncError("仓库名无效。")
        response = self.fetch(f"/repos/{name}")
        if response.status_code == 404:
            return {}
        data = _json(response)
        if (
            not is_public(data)
            or str(data.get("full_name")).lower() != name.lower()
            or not number(data.get("id"))
        ):
            return {}
        return {
            "id": data["id"],
            "homepage": public_url(data.get("homepage")),
            "discussions": data.get("has_discussions") is True,
            "description": text(data.get("description")),
        }

    @cached
    def people(self, project_id, name, page):
        if self.public_repo(name).get("id") != project_id:
            raise SyncError("仓库已更名或不可公开访问，请先重新同步项目。")
        rows, more = self.listing(f"/repos/{name}/contributors", per_page=100, page=page)
        people = []
        for row in rows:
            login, uid = row.get("login"), number(row.get("id"))
            if (
                row.get("type") != "User"
                or not uid
                or not isinstance(login, str)
                or not LOGIN.fullmatch(login)
            ):
                continue
            people.append({"login": login, "id": uid, "count": number(row.get("contributions"))})
        return people, more

    @cached
    def profile(self, uid, login):
        response = self.fetch(f"/users/{login}")
        if response.status_code == 404:
            raise SyncError("此主页已不可用。")
        row = _json(response)
        if row.get("id") != uid or row.get("login") != login or row.get("type") != "User":
            raise SyncError("账号信息已变动，请稍后重新打开贡献者列表。")
        website = row.get("blog")
        if isinstance(website, str) and re.match(r"^[\w-]+(?:\.[\w-]+)+(/|$)", website):
            website = "https://" + website
        links = [entry(website, "主页")]
        bio = row.get("bio") if isinstance(row.get("bio"), str) else ""
        links.extend(social_account(url.rstrip(".,;。!，"), "简介") for url in PLAIN_URL.findall(bio))
        handle = row.get("twitter_username")
        if isinstance(handle, str) and re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
            links.append(entry(f"https://x.com/{handle}", "主页"))
        return {
            "name": text(row.get("name"), 80),
            "location": text(row.get("location"), 120),
            "region": location_label(text(row.get("location"), 120)),
            "bio": text(row.get("bio")),
            "repos": number(row.get("public_repos")),
            "links": unique_links(links),
            "mail_hint": public_mail(row.get("email")) or has_mail(bio),
        }

    @cached
    def socials(self, login):
        rows, _ = self.listing(f"/users/{login}/social_accounts")
        return unique_links(entry(row.get("url"), "社交链接") for row in rows)

    @cached
    def readme(self, name, personal=False, login="", first_person=False):
        if not REPO.fullmatch(name):
            raise SyncError("仓库名无效。")
        if "Authorization" in self.headers and not self.public_repo(name):
            return {}
        response = self.fetch(f"/repos/{name}/readme")
        if response.status_code == 404:
            return {}
        return readme_details(readme_bytes(response), name, personal, login, first_person)

    @cached
    def owned(self, uid, login, page):
        rows, more = self.listing(
            f"/users/{login}/repos",
            type="owner",
            sort="pushed",
            direction="desc",
            per_page=12,
            page=page,
        )
        repos = []
        for row in rows:
            name = row.get("full_name")
            owner = row.get("owner")
            if (
                not is_public(row)
                or not isinstance(owner, dict)
                or owner.get("id") != uid
                or not isinstance(name, str)
                or not REPO.fullmatch(name)
                or not name.lower().startswith(login.lower() + "/")
                or name.split("/")[1].lower() == login.lower()
            ):
                continue
            repos.append(
                {
                    "name": name,
                    "description": text(row.get("description")),
                    "stars": number(row.get("stargazers_count")),
                    "language": text(row.get("language"), 40),
                    "homepage": public_url(row.get("homepage")),
                    "discussions": row.get("has_discussions") is True,
                    "archived": row.get("archived") is True,
                    "fork": row.get("fork") is True,
                    "own_text": row.get("fork") is False,
                    "pushed": text(row.get("pushed_at"), 10),
                }
            )
        return repos, more

    @cached
    def merged(self, uid, login, page, exclude):
        query = f"author:{login} is:public is:pr is:merged -user:{login}"
        if exclude:
            query += f" -repo:{exclude}"
        response = self.fetch(
            "/search/issues",
            params={
                "q": query,
                "sort": "updated",
                "order": "desc",
                "per_page": 20,
                "page": page,
            },
        )
        data = _json(response)
        if data.get("incomplete_results"):
            raise SyncError("GitHub 返回的 PR 搜索结果不完整，请稍后重试。")
        repos = {}
        for row in records(data.get("items")):
            user, pr = row.get("user"), row.get("pull_request")
            if (
                not isinstance(user, dict)
                or user.get("id") != uid
                or str(user.get("login", login)).lower() != login.lower()
                or not isinstance(pr, dict)
                or not pr.get("merged_at")
            ):
                continue
            name = str(row.get("repository_url")).removeprefix("https://api.github.com/repos/")
            num = number(row.get("number"))
            if (
                not num
                or not REPO.fullmatch(name)
                or name.lower() == exclude.lower()
                or name.split("/")[0].lower() == login.lower()
            ):
                continue
            repo = repos.setdefault(name, {"name": name, "pulls": []})
            body = row.get("body")
            repo["pulls"].append(
                {
                    "num": num,
                    "title": text(row.get("title"), 140),
                    "date": text(pr["merged_at"], 10),
                    "socials": project_socials(body, login, first_person=True)
                    if isinstance(body, str) and len(body) <= 65536 and "https://" in body
                    else [],
                }
            )
        return list(repos.values()), page < 50 and "next" in response.links
