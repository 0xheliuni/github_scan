"""Offline project sync integration tests; no GitHub account or network required."""

import base64
import json
from datetime import UTC, datetime
from io import StringIO
from unittest.mock import patch

import requests
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from .models import CommunityLink, Project, Snapshot
from .sync import SyncError, extract_candidates, sync_project, sync_projects


def reply(body=None, status=200, **headers):
    response = requests.Response()
    response._content = json.dumps(body).encode()
    response.status_code = status
    response.headers.update(headers)
    return response


def repo(pk=1, name="demo/project", **extra):
    return {
        "id": pk,
        "full_name": name,
        "private": False,
        "fork": False,
        "stargazers_count": 4200,
        "forks_count": 51,
        "topics": ["developer-tools"],
        "pushed_at": "2026-01-01T00:01:02Z",
        "language": "Go",
        **extra,
    }


def readme(text):
    return reply(
        {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}, ETag='"sample"'
    )


class SyncTests(TestCase):
    def setUp(self):
        self.get = self.enterContext(patch("requests.Session.get"))
        self.enterContext(patch("directory.sync.time.sleep"))
        self.enterContext(patch.dict("os.environ", {"GITHUB_TOKEN": ""}))

    def test_extract_community_links_only(self):
        md = """
[![](https://image.example/b.png)](https://DISCORD.GG/AbC-9?utm_source=foo)
[Duplicate](https://discord.gg/AbC-9/)
[Chat](https://matrix.to/#/#room:example.org)
<a href="https://github.com/demo/project/discussions">Forum</a>

[Person](https://t.me/user)
[Author](https://linkedin.com/in/user)
[Contact](mailto:owner@example.org)
[Old one](https://github.com/other/repo/discussions)
[Other](https://discord.gg.example.com/xyz)
[Other](https://user@discord.gg/xyz)
[Other](http://discord.gg/xyz)
~~~md
[Fake](https://discord.gg/Fake)
~~~
"""
        self.assertEqual(
            extract_candidates(md, "demo/project"),
            {
                "https://discord.gg/AbC-9": ("discord", "community"),
                "https://matrix.to/#/#room:example.org": ("matrix", "community"),
                "https://github.com/demo/project/discussions": ("discussions", "forum"),
            },
        )
        self.get.assert_not_called()

    def test_sample_rename_and_readme_recheck(self):
        self.get.side_effect = [
            reply(repo()),
            readme("[Invite](https://discord.gg/ABC)"),
            reply(repo()),
            reply(status=304),
            reply(repo(name="demo/renamed", stargazers_count=4350)),
            readme("[Invite](https://discord.gg/NEW)"),
        ]
        project = sync_project("demo/project")
        link = project.links.get()
        self.assertEqual((link.status, link.kind, link.source_kind), ("pending", "community", "readme"))
        link.status = "approved"
        link.checked_at = datetime.now(UTC)
        link.save()
        manual = project.links.create(
            url="https://example.org/forum",
            platform="forum",
            kind="forum",
            source_kind="manual",
            source_url="https://example.org",
        )
        sync_project("demo/project")
        self.assertEqual(self.get.call_args.kwargs["headers"], {"If-None-Match": '"sample"'})
        link.refresh_from_db()
        self.assertEqual(link.status, "approved")
        sync_project("demo/renamed")
        link.refresh_from_db()
        manual.refresh_from_db()
        self.assertEqual(link.status, "stale")
        self.assertIsNone(link.checked_at)
        self.assertEqual(manual.status, "pending")
        self.assertEqual(Project.objects.get().full_name, "demo/renamed")
        self.assertEqual(Snapshot.objects.get().stars, 4350)
        self.assertEqual(CommunityLink.objects.count(), 3)

    def test_topic_overlap_and_excluded_repositories(self):
        one, two, three = repo(), repo(2, "org/two"), repo(3, "org/three")
        self.get.side_effect = [
            reply({"items": [repo(4, fork=True), one, two]}),
            reply({"items": [repo(5, private=True), one, three]}),
            reply(one),
            readme("[Invite](https://discord.gg/ABC)"),
            reply(two),
            reply(status=404),
            reply(three),
            reply(status=404),
        ]
        self.assertEqual(
            sync_projects(["foo", "bar"], limit=3),
            {
                "synced": 3,
                "candidates": 1,
                "errors": [],
            },
        )
        self.assertEqual(self.get.call_count, 8)
        for call in self.get.call_args_list:
            self.assertTrue(call.args[0].startswith("https://api.github.com/"))
            self.assertFalse(call.kwargs["allow_redirects"])

    def test_invalid_inputs_and_private_or_profile_repos(self):
        for name in ("../repo", "x/..", "a/b/readme", "foo/bar?x=1", "https://example.org"):
            with self.assertRaises(SyncError):
                sync_project(name)
        with self.assertRaises(CommandError):
            call_command("sync_projects", "--topic", "invalid:q")
        self.get.assert_not_called()
        self.get.side_effect = [
            reply(repo(private=True)),
            reply(repo(name="demo/demo", owner={"type": "User"})),
            reply(status=301, Location="https://example.org/repositories/3"),
        ]
        for name in ("demo/project", "demo/demo", "demo/old"):
            with self.assertRaises(SyncError):
                sync_project(name)
        self.assertEqual(self.get.call_count, 3)
        self.assertFalse(Project.objects.exists())

    def test_partial_search_and_limit_stop(self):
        Project.objects.create(pk=1, full_name="demo/project")
        Project.objects.create(pk=2, full_name="demo/two")
        self.get.side_effect = [
            reply({"incomplete_results": True, "items": [repo()]}),
            reply(status=429, **{"Retry-After": "123"}),
        ]
        with self.assertRaisesRegex(SyncError, "不完整"):
            sync_projects(["foo"])
        result = sync_projects(refresh=True)
        self.assertIn("123", result["errors"][0])
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(Project.objects.filter(active=True).count(), 2)
        self.assertFalse(Snapshot.objects.exists())

    def test_refresh_command_skips_samples_and_retries_transient_failures(self):
        Project.objects.create(pk=1, full_name="demo/project")
        Project.objects.create(pk=2, full_name="synthetic/fixture", sample=True)
        Project.objects.create(pk=3, full_name="demo/disabled", active=False)
        self.get.side_effect = [requests.Timeout(), reply(status=503), reply(repo())]
        out = StringIO()
        call_command("sync_projects", "--refresh", stdout=out)
        self.assertIn("1 个项目", out.getvalue())
        self.assertEqual(self.get.call_count, 3)
        self.assertEqual(Snapshot.objects.get().project_id, 1)

    def test_invalid_readme_preserves_review(self):
        project = Project.objects.create(pk=1, full_name="demo/project")
        link = project.links.create(
            url="https://discord.gg/abc",
            platform="discord",
            kind="community",
            source_url=project.github,
            status="approved",
            checked_at=datetime.now(UTC),
        )
        self.get.side_effect = [reply(repo()), reply({"encoding": "none", "content": ""})]
        summary = sync_projects(refresh=True, readmes=True)
        self.assertEqual(len(summary["errors"]), 1)
        self.assertEqual(summary["synced"], 1)
        link.refresh_from_db()
        self.assertEqual(link.state, "approved")
