"""Ephemeral, read-only channel discovery for a verified contributor on the current page."""

from time import time

from django.core.cache import cache

from signups.delivery import hold_contact

from .contributors import (
    contact_restriction,
    is_contact,
    link_key,
    project_socials,
    unique_links,
)
from .quota import PauseSync, SyncError

CONTACT_STATES = {
    "unknown": "待检查",
    "found": "有公开联系方式",
    "none": "无公开联系方式",
    "hold": "请勿联系",
}
TTL = 600


def _key(person):
    return f"atlas:contact:{person['id']}:{person['login']}"


def _status(profile, hits):
    if profile == "hold":
        return "hold"
    if any(item["until"] > time() for item in hits):
        return "found"
    return profile or "unknown"


def roster_status(people):
    keys = [_key(p) for p in people]
    saved = cache.get_many(keys + [k + ":projects" for k in keys])
    for person, key in zip(people, keys):
        state = _status(saved.get(key), saved.get(key + ":projects", []))
        yield {**person, "state": state, "badge": CONTACT_STATES[state]}


class Discovery:
    """Resolve links only from this person's public profile and verified work lists."""

    def __init__(self, client, person):
        self.client = client
        self.uid, self.login = person["id"], person["login"]
        self.key = _key(person)
        self.errors = []
        self.paused = False
        self.profile = self.read(client.profile, self.uid, self.login)
        self.readme = {}
        self.restriction = ""
        self.links = []
        self.hits = {}
        self.exclude = ""
        self.base = "unknown"
        if not self.profile:
            cache.delete(self.key)
            return
        socials = []
        if contact_restriction(self.profile, {}) != "all":
            socials = self.read(client.socials, self.login, default=[])
            self.readme = self.read(client.readme, f"{self.login}/{self.login}", True, default={})
        self.restriction = contact_restriction(self.profile, self.readme)
        if self.restriction:
            hold_contact(self.uid, self.restriction)
        if self.restriction == "all":
            self.base = "hold"
            cache.delete(self.key + ":projects")
        else:
            self.links = unique_links(self.profile["links"] + socials + self.readme.get("links", []))
            if (
                self.profile["mail_hint"]
                or self.readme.get("mail_hint")
                or any(is_contact(link) for link in self.links)
            ):
                self.base = "found"
            elif not self.errors:
                self.base = "none"
            self.hits = {
                link["url"]: link
                for link in cache.get(self.key + ":projects", [])
                if link["until"] > time()
            }
        if self.base == "unknown":
            cache.delete(self.key)
        else:
            cache.set(self.key, self.base, TTL)

    def read(self, fn, *args, default=None):
        try:
            return fn(*args)
        except SyncError as exc:
            if str(exc) not in self.errors:
                self.errors.append(str(exc))
            self.paused |= isinstance(exc, PauseSync)
            return default

    @property
    def status(self):
        return _status(self.base, self.hits.values())

    @property
    def extras(self):
        direct = {link_key(link) for link in self.links}
        return [
            link
            for key, link in self.hits.items()
            if key not in direct and link["repo"].lower() != self.exclude
        ]

    def record(self, links, name, merged, source, suffix):
        if not links or self.restriction == "all":
            return
        changed = False
        for link in links:
            if link["url"] not in self.hits and len(self.hits) < 16:
                self.hits[link["url"]] = {
                    **link,
                    "repo": name,
                    "section": "参与项目" if merged else "自有仓库",
                    "label": source,
                    "origin": f"https://github.com/{name}{suffix}",
                    "until": time() + TTL,
                }
                changed = True
        if changed:
            cache.set(self.key + ":projects", list(self.hits.values()), TTL)

    def repositories(self, merged, page, exclude="", *, inspect="", advance=False, automatic=False):
        self.exclude = exclude.lower()
        if merged:
            repos, more = self.read(
                self.client.merged, self.uid, self.login, page, exclude, default=([], False)
            )
        else:
            repos, more = self.read(self.client.owned, self.uid, self.login, page, default=([], False))
        checked = 0
        for idx, repo in enumerate(repos):
            name = repo["name"]
            repo["expanded"] = name == inspect
            if self.restriction == "all" and not repo["expanded"]:
                continue
            if not merged and repo.get("description"):
                self.record(
                    project_socials(repo["description"], self.login, first_person=repo["own_text"]),
                    name,
                    False,
                    "仓库简介",
                    "",
                )
            for pr in repo.get("pulls", []):
                self.record(pr["socials"], name, True, f"PR #{pr['num']}", f"/pull/{pr['num']}")
            args = (
                name,
                False,
                self.login if self.restriction != "all" else "",
                repo.get("own_text", False),
            )
            details = self.client.readme.peek(*args)
            # Advance at most one unread repository per POST. The browser never supplies
            # an arbitrary URL; the server selects the next entry from GitHub's list.
            probe = advance and details is None and (not automatic or idx < 3)
            if probe:
                advance = False
            if repo["expanded"] or probe:
                if merged:
                    metadata = self.read(self.client.public_repo, name)
                    if not metadata:
                        if not self.errors:
                            self.errors.append("这个参与项目已更名或不再公开。")
                        continue
                    repo.update(metadata)
                details = self.read(self.client.readme, *args)
            if details is not None:
                checked += 1
                repo["readme"] = details
                self.record(details.get("socials", []), name, merged, "README", "#readme")
        return repos, more, checked
