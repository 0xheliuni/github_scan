"""All GitHub responses are synthetic; no live network or stored personal records."""

from unittest.mock import patch

import requests
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from signups.models import Member

from .contributors import Explorer, public_url, readme_details
from .models import CommunityLink, Project
from .test_sync import readme, reply, repo

ACCOUNT = {"id": 7, "type": "User", "login": "atlas-tester", "contributions": 88}
SECOND = {**ACCOUNT, "id": 8, "login": "second"}
NEXT = '<https://api.github.com/repos/a/b/contributors?page=2>; rel="next"'


@override_settings(DEMO_MODE=False)
class ContributorTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create(username="staff", is_staff=True))
        self.project = Project.objects.create(pk=1, full_name="demo/project")
        self.list_url = reverse("contributors", args=[1])
        self.detail = reverse("contributor", args=[1, 7])
        cache.clear()
        self.addCleanup(cache.clear)
        self.get = self.enterContext(patch("requests.Session.get"))
        self.enterContext(
            patch.dict("os.environ", {"GITHUB_TOKEN": "worker-only", "GITHUB_PUBLIC_TOKEN": ""})
        )

    def test_roster_is_paginated_and_does_not_read_profiles(self):
        bot = {**ACCOUNT, "login": "robot", "type": "Bot"}
        anon = {"type": "Anonymous", "email": "private@example.org"}
        self.get.side_effect = [
            reply(repo()),
            reply([ACCOUNT, anon, bot, SECOND], Link=NEXT),
            reply(status=204),
        ]
        self.assertContains(self.client.get("/projects/1/"), self.list_url)
        self.get.assert_not_called()
        r = self.client.get(self.list_url)
        self.assertContains(r, self.detail)
        self.assertContains(r, "88 次贡献")
        self.assertContains(r, "下一页")
        self.assertNotContains(r, "robot")
        self.assertNotContains(r, "private@example.org")
        self.assertIn("no-store", r.headers["Cache-Control"])
        self.assertEqual(self.get.call_count, 2)
        self.assertContains(self.client.get(self.list_url, {"page": 2}), "没有可展示")
        self.assertEqual(self.get.call_args.kwargs["params"], {"page": 2, "per_page": 100})
        self.assertFalse(self.get.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.get.call_count, 3)

    def test_detail_sources_cache_scope_and_no_persistence(self):
        user = {
            **ACCOUNT,
            "email": "hidden@example.org",
            "name": "Test",
            "blog": "docs.example.org",
            "bio": "<script>hi()</script> hidden@example.org",
            "public_repos": 4,
        }
        owned = repo(
            5,
            "atlas-tester/good",
            owner=ACCOUNT,
            has_discussions=True,
            homepage="https://docs.example.org",
        )
        self.get.side_effect = [
            reply(repo()),
            reply([ACCOUNT, SECOND]),
            reply(user),
            reply([{"url": "https://linkedin.com/in/test"}, {"url": "javascript:alert(1)"}]),
            readme(
                "[Contact me](https://docs.example.org/talk) [My badge](https://linkedin.com/in/test/) [Mail](mailto:hidden@example.org)"
            ),
            reply(
                [
                    owned,
                    {**owned, "private": True, "full_name": "atlas-tester/secret"},
                    {**owned, "full_name": "atlas-tester/atlas-tester"},
                ],
                Link=NEXT,
            ),
            readme("[Community](https://discord.gg/demo) [Person](https://linkedin.com/in/else)"),
        ]
        r = self.client.get(self.detail, {"inspect": "other/unknown"})
        for phrase in [
            "联系说明",
            "https://docs.example.org/talk",
            "邮箱说明",
            "&lt;script&gt;",
            "atlas-tester/good/discussions",
            "下一位",
            "下一页",
        ]:
            self.assertContains(r, phrase)
        for phrase in ["hidden@example", "javascript:", "atlas-tester/secret", "<script>hi()"]:
            self.assertNotContains(r, phrase)
        self.assertContains(r, "linkedin.com/in/test", count=1)
        self.assertEqual(self.get.call_count, 6)
        r = self.client.get(self.detail, {"inspect": "atlas-tester/good"})
        self.assertContains(r, "discord.gg/demo")
        self.assertNotContains(r, "linkedin.com/in/else")
        self.assertEqual(self.get.call_count, 7)
        self.assertEqual(
            self.get.call_args.args[0], "https://api.github.com/repos/atlas-tester/good/readme"
        )
        self.assertFalse(CommunityLink.objects.exists())
        self.assertFalse(Member.objects.exists())
        self.assertNotContains(self.client.get(reverse("export_csv")), "atlas-tester")
        Member.objects.create(github_id=7, do_not_contact=True)
        self.assertEqual(self.client.get(self.detail).status_code, 404)
        self.assertNotContains(self.client.get(self.list_url), "atlas-tester")

    def test_merged_pr_authorship_and_grouping(self):
        pr = {
            "user": ACCOUNT,
            "pull_request": {"merged_at": "2026-01-01T00:00:00Z"},
            "number": 13,
            "repository_url": "https://api.github.com/repos/org/lib",
            "title": "Change",
        }
        self.get.side_effect = [
            reply(repo()),
            reply([ACCOUNT]),
            reply(ACCOUNT),
            reply([]),
            reply(status=404),
            reply(
                {
                    "items": [
                        pr,
                        {**pr, "number": 14},
                        {**pr, "user": SECOND, "title": "Other"},
                        {**pr, "pull_request": {}, "title": "OpenPR"},
                    ]
                }
            ),
            reply(repo(2, "org/lib", has_discussions=True)),
            readme("[Chat](https://discord.gg/team)"),
        ]
        r = self.client.get(self.detail, {"tab": "merged", "others": "1", "inspect": "org/lib"})
        self.assertContains(r, "org/lib/discussions")
        self.assertIn("-repo:demo/project", self.get.call_args_list[5].kwargs["params"]["q"])
        self.assertEqual(len(r.context["repos"]), 1)
        self.assertContains(r, "org/lib/pull/14")
        self.assertNotContains(r, "OpenPR")
        self.assertNotContains(r, "Other")
        self.assertContains(r, "discord.gg/team")
        self.assertIn("is:public", self.get.call_args_list[5].kwargs["params"]["q"])

    def test_nonmembers_samples_permissions_and_invalid_pages(self):
        self.assertEqual(self.client.get(self.list_url, {"page": "-1"}).status_code, 404)
        self.assertEqual(self.client.post(self.list_url).status_code, 405)
        Project.objects.create(pk=2, full_name="demo/sample", sample=True)
        self.assertEqual(self.client.get(reverse("contributors", args=[2])).status_code, 404)
        self.get.assert_not_called()
        self.get.side_effect = [reply(repo()), reply([SECOND])]
        self.assertEqual(self.client.get(self.detail).status_code, 404)
        self.assertEqual(self.get.call_count, 2)
        self.client.force_login(User.objects.create(username="visitor"))
        self.assertEqual(self.client.get(self.detail).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.list_url).status_code, 302)

    def test_invalid_identity_stops_follow_up(self):
        self.get.side_effect = [reply(repo()), reply([ACCOUNT]), reply(SECOND)]
        self.assertContains(self.client.get(self.detail), "账号信息已变动")
        self.assertEqual(self.get.call_count, 3)

    def test_partial_failure_and_quota(self):
        self.get.side_effect = [
            reply(repo()),
            reply([ACCOUNT]),
            reply({**ACCOUNT, "bio": "Build tools"}),
            requests.Timeout(),
            reply(status=404),
            reply(status=429, **{"Retry-After": "90"}),
        ]
        r = self.client.get(self.detail)
        self.assertContains(r, "Build tools")
        self.assertContains(r, "90 秒")
        self.assertContains(r, "连接 GitHub 失败")
        self.assertContains(self.client.get(self.detail), "90 秒")
        self.assertEqual(self.get.call_count, 6)

    def test_public_only_token_and_source_validation(self):
        with Explorer() as client:
            self.assertNotIn("Authorization", client.headers)
        with patch.dict("os.environ", {"GITHUB_PUBLIC_TOKEN": "public-only"}), Explorer() as client:
            self.assertEqual(client.headers["Authorization"], "Bearer public-only")
            self.get.side_effect = [
                reply(repo(private=True)),
                reply(repo(pk=77, name="demo/project")),
            ]
            self.assertEqual(client.readme("demo/project", False), {})
            self.assertContains(self.client.get(self.list_url), "仓库已更名")
            self.assertEqual(self.get.call_count, 1)

    def test_contact_context_without_raw_mail_or_code(self):
        md = b"No DMs. Reach me at me@example.com.\n\nhttps://bsky.app/profile/atlas\n\n```\nhttps://t.me/hidden\n```"
        result = readme_details(md, "a/a", True)
        self.assertIn("No DMs", result["preferences"][0])
        self.assertNotIn("me@example", str(result))
        self.assertEqual([link["title"] for link in result["links"]], ["Bluesky"])

    def test_project_branded_community_links_are_only_displayed_as_candidates(self):
        md = b"[Discord](https://project.example.org/join) [Talk](https://community.example.org) [Contact me](https://linkedin.com/in/sample)"
        result = readme_details(md, "org/repo", False)
        self.assertEqual([link["title"] for link in result["links"]], ["Discord", "项目社区"])
        self.assertFalse(CommunityLink.objects.exists())
        self.get.assert_not_called()

    def test_link_validation_and_source_separation(self):
        for unsafe in [
            "https://user:pw@example.com",
            "https://localhost",
            "https://127.0.0.1/",
            "javascript:alert(1)",
            "http://example.org/",
            "https://example.org/?token=secret",
            "https://example.org/abc%40example.com",
            "https://example.org\\@example.net",
        ]:
            self.assertEqual(public_url(unsafe), "")
        md = b"""<a href="https://demo.example.org/talk">Contact me</a>

[![](https://example.com/img)](https://cal.com/atlas)

~~~md
[Contact](https://example.com/fake)
~~~"""
        self.assertEqual(
            [x["title"] for x in readme_details(md, "a/a", True)["links"]],
            ["联系说明", "预约 · Cal.com"],
        )
        self.get.assert_not_called()


@override_settings(DEMO_MODE=False)
class ContactChecks(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create(username="reader", is_staff=True))
        Project.objects.create(pk=1, full_name="demo/project")
        self.url = reverse("check_contributor", args=[1, 7])
        self.detail = reverse("contributor", args=[1, 7])
        self.roster = reverse("contributors", args=[1])
        cache.clear()
        self.addCleanup(cache.clear)
        self.get = self.enterContext(patch("requests.Session.get"))
        self.enterContext(patch.dict("os.environ", {"GITHUB_PUBLIC_TOKEN": ""}))

    def profile(self, **fields):
        return [
            reply(repo()),
            reply([ACCOUNT, SECOND]),
            reply({**ACCOUNT, **fields}),
            reply([]),
            reply(status=404),
        ]

    def test_status_filter_unknown_empty_and_public_hint(self):
        self.get.side_effect = self.profile(
            blog="https://example.org", email="7+n@users.noreply.github.com"
        ) + [
            reply({**SECOND, "email": "person@example.org"}),
            reply([]),
            reply(status=404),
        ]
        before = self.client.get(self.roster)
        self.assertContains(before, 'data-state="unknown"', count=2)
        self.assertContains(before, 'value="none"')
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(self.client.post(self.url).json()["state"], "none")
        other = self.client.post(reverse("check_contributor", args=[1, 8]))
        self.assertEqual(other.json()["state"], "found")
        self.assertNotContains(other, "person@example.org")
        filtered = self.client.get(self.roster, {"contact": "none"})
        self.assertEqual([p["state"] for p in filtered.context["people"]], ["none", "found"])
        self.assertContains(filtered, 'value="none" selected')
        self.assertNotContains(filtered, "person@example.org")
        self.assertIn("no-store", other.headers["Cache-Control"])
        self.assertEqual(self.get.call_count, 8)
        self.assertFalse(Member.objects.exists())

    def test_unavailable_not_classified_as_absent(self):
        self.get.side_effect = [
            reply(repo()),
            reply([ACCOUNT]),
            reply(ACCOUNT),
            requests.Timeout(),
            readme("No public links here."),
        ]
        data = self.client.post(self.url).json()
        self.assertEqual(data["state"], "unknown")
        self.assertTrue(data["error"])
        self.assertContains(self.client.get(self.roster), 'data-state="unknown"')
        self.get.side_effect = [reply([{"url": "https://www.linkedin.com/in/dev"}])]
        self.assertEqual(self.client.post(self.url).json()["state"], "found")

    def test_automatic_checks_respect_reserve_and_stop_on_rate_limit(self):
        from datetime import timedelta

        from django.utils.timezone import now

        from .models import ApiWindow

        self.get.side_effect = self.profile()
        self.client.get(self.roster)
        ApiWindow.objects.create(
            bucket="ip:core", remaining=12, capacity=60, resets_at=now() + timedelta(minutes=5)
        )
        data = self.client.post(self.url, {"scope": "owned"}).json()
        self.assertTrue(data["paused"])
        self.assertEqual(data["state"], "unknown")
        self.assertEqual(self.get.call_count, 2)
        ApiWindow.objects.all().delete()
        self.get.side_effect = [reply(ACCOUNT), reply(status=429, **{"Retry-After": "90"})]
        self.assertTrue(self.client.post(self.url).json()["paused"])
        self.assertEqual(self.get.call_count, 4)

    def test_profile_and_readme_public_hints_without_contact_storage(self):
        self.get.side_effect = self.profile(bio="Bluesky: https://bsky.app/profile/dev.bsky.social")
        self.assertEqual(self.client.post(self.url).json()["state"], "found")
        self.assertContains(self.client.get(self.roster), 'data-state="found"')
        self.assertFalse(Member.objects.exists())
        self.assertTrue(
            readme_details(b"Contact me at developer@example.org", "demo/demo", True)["mail_hint"]
        )
        self.assertFalse(readme_details(b"`developer@example.org`", "demo/demo", True)["mail_hint"])
        self.assertFalse(
            readme_details(b"[Contact](mailto:no-reply@example.org)", "demo/demo", True)["mail_hint"]
        )

    def test_checks_are_scoped_to_verified_visible_contributor(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(self.client.post(self.url, {"scope": "external"}).status_code, 404)
        self.assertEqual(self.client.post(self.url + "?repo_page=-1").status_code, 404)
        self.assertEqual(
            self.client.post(self.url + "?repo_page=51", {"scope": "merged"}).status_code, 404
        )
        self.get.assert_not_called()
        self.get.side_effect = [reply(repo()), reply([ACCOUNT])]
        self.assertEqual(self.client.post(reverse("check_contributor", args=[1, 8])).status_code, 404)
        Member.objects.create(github_id=7, do_not_contact=True)
        self.assertEqual(self.client.post(self.url, {"scope": "merged"}).status_code, 404)
        self.assertEqual(self.get.call_count, 2)
        self.client.force_login(User.objects.create(username="other"))
        self.assertEqual(self.client.post(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(self.url).status_code, 302)

    def test_no_contact_opt_out_prevents_project_check(self):
        self.get.side_effect = self.profile(bio="Do not contact me.", twitter_username="skip")
        response = self.client.post(self.url, {"scope": "merged"}).json()
        self.assertEqual(response["state"], "hold")
        self.assertNotIn("html", response)
        self.assertEqual(self.get.call_count, 3)
        self.assertFalse(Member.objects.exists())

    def test_owned_readme_attribution_updates_roster_and_reuses_cache(self):
        self.get.side_effect = self.profile() + [
            reply(
                [
                    repo(3, "atlas-tester/tools", owner=ACCOUNT),
                    repo(4, "atlas-tester/fork", owner=ACCOUNT, fork=True),
                ]
            ),
            readme(
                "Contact me on [X](https://twitter.com/DevFoo?utm_source=x)\n[Join](https://discord.gg/team)\n@another [X](https://x.com/another)"
            ),
            readme("Follow me on [X](https://x.com/original_owner)"),
        ]
        self.assertEqual(self.client.post(self.url).json()["state"], "none")
        check = self.client.post(self.url, {"scope": "owned", "url": "https://example.org/other"}).json()
        self.assertEqual((check["state"], check["checked"], check["total"]), ("found", 1, 2))
        self.assertIn("https://x.com/devfoo", check["html"])
        self.assertIn("atlas-tester/tools#readme", check["html"])
        self.assertNotIn("discord.gg", check["html"])
        self.assertNotIn("/another", check["html"])
        self.assertEqual(self.get.call_count, 7)
        self.assertEqual(
            self.get.call_args.args[0], "https://api.github.com/repos/atlas-tester/tools/readme"
        )
        result = self.client.post(self.url, {"scope": "owned"}).json()
        self.assertEqual(result["checked"], 2)
        self.assertNotIn("original_owner", result["html"])
        self.assertEqual(self.client.post(self.url, {"scope": "owned"}).json()["checked"], 2)
        self.assertEqual(self.get.call_count, 8)
        self.assertContains(self.client.get(self.roster), 'data-state="found"')
        details = self.client.get(self.detail, {"inspect": "atlas-tester/tools"})
        self.assertContains(details, "https://discord.gg/team")
        self.assertContains(details, "https://x.com/devfoo")
        self.assertEqual(self.get.call_count, 8)
        self.assertFalse(CommunityLink.objects.exists())
        self.assertNotContains(self.client.get(reverse("export_csv")), "devfoo")

    def test_merged_sources_require_author_and_explicit_evidence(self):
        pr = {
            "user": ACCOUNT,
            "number": 4,
            "pull_request": {"merged_at": "2026-01-01"},
            "repository_url": "https://api.github.com/repos/org/tools",
            "body": "Follow me on https://bsky.app/profile/developer.test",
        }
        self.get.side_effect = self.profile() + [
            reply(
                {
                    "items": [
                        pr,
                        {**pr, "user": SECOND, "body": "Reach me on https://t.me/notthem"},
                        {**pr, "number": 5, "body": "Example: https://x.com/thirdparty"},
                    ]
                }
            ),
            reply(repo(9, "org/tools")),
            readme(
                "Contact me [X](https://x.com/orgadmin)\n[@atlas-tester](https://github.com/atlas-tester) [LinkedIn](https://linkedin.com/in/sample)\n@second [Telegram](https://t.me/not_them)\n[Discord](https://discord.gg/project)"
            ),
        ]
        data = self.client.post(self.url, {"scope": "merged"}).json()
        self.assertEqual(data["checked"], 1)
        for term in [
            "https://linkedin.com/in/sample",
            "https://bsky.app/profile/developer.test",
            "org/tools/pull/4",
            "org/tools#readme",
        ]:
            self.assertIn(term, data["html"])
        for term in ["thirdparty", "orgadmin", "discord.gg", "t.me/"]:
            self.assertNotIn(term, data["html"])
        self.assertEqual(self.get.call_count, 8)
        self.assertFalse(Member.objects.exists())

    def test_automatic_work_is_bounded_and_explicit_continuation_advances(self):
        self.get.side_effect = (
            self.profile()
            + [reply([repo(4 + i, f"atlas-tester/proj{i}", owner=ACCOUNT) for i in range(4)])]
            + [reply(status=404) for i in range(4)]
        )
        for wanted in [1, 2, 3, 3]:
            result = self.client.post(self.url, {"scope": "owned", "auto": "1"}).json()
            self.assertEqual(result["checked"], wanted)
        self.assertEqual(self.get.call_count, 9)
        self.assertEqual(self.client.post(self.url, {"scope": "owned"}).json()["checked"], 4)
        self.assertEqual(self.get.call_count, 10)

    def test_reject_ambiguous_group_code_post_and_unsafe_links(self):
        from .contributors import project_socials

        markdown = """@atlas-tester [Company](https://linkedin.com/company/hello) [Community](https://t.me/ourteam)
@atlas-tester @second [Link](https://x.com/second)
@atlas-tester-2 https://x.com/else
@atlas-tester https://x.com/writer/status/123
@atlas-tester https://discord.gg/dev
@atlas-tester https://t.me/+secret
@atlas-tester https://x.com/test?token=test
@atlas-tester `https://x.com/quoted`
> @atlas-tester https://instagram.com/copied

~~~
@atlas-tester https://t.me/hidden
~~~
@atlas-tester [X](https://x.com/Good) [X2](https://twitter.com/good/)
@atlas-tester https://t.me/developer
"""
        self.assertEqual(
            [a["url"] for a in project_socials(markdown, ACCOUNT["login"])],
            ["https://x.com/good", "https://t.me/developer"],
        )
