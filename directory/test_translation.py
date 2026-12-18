"""Translation behaviour is testable without model downloads or GitHub requests."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from signups.models import Campaign, Invitation, Member, Registration

from .models import Bookmark, Project
from .translation import chinese


class TranslationTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    @patch("directory.translation._translate")
    def test_skip_non_prose_and_existing_chinese(self, translate):
        for value in (
            None,
            "",
            "  ",
            "基于 Python 和 Django 构建",
            "Python",
            "org/repo",
            "@alice",
            "https://github.com/a/b",
            "demo.example.org",
            "a@example.org",
            "12.1.2",
        ):
            self.assertEqual(chinese(value), "")
        translate.assert_not_called()

    @patch("directory.translation._translate", return_value=["欢迎参与开源协作。"])
    def test_exclude_addresses_and_cache_by_source_only(self, translate):
        source = "Help build open source. https://example.org/ @demo"
        self.assertEqual(chinese(source), "欢迎参与开源协作。")
        self.assertEqual(chinese(source), "欢迎参与开源协作。")
        translate.assert_called_once_with(["Help build open source."])
        chinese("Help build open source software.")
        self.assertEqual(translate.call_count, 2)

    @patch("directory.translation._translate", return_value=["新的译文。"])
    def test_reviewed_and_unseen_sentences_in_order(self, translate):
        self.assertEqual(chinese("No DMs"), "请勿私信。")
        self.assertEqual(chinese("No DMs. Try the forum."), "请勿私信。新的译文。")
        translate.assert_called_once_with(["Try the forum."])

    def test_unavailable_engine_or_no_chinese_does_not_produce_a_label(self):
        with patch("directory.translation._engine", return_value=None):
            self.assertEqual(chinese("Try our tools"), "")
        with patch("directory.translation._translate", return_value=["Try our tools"]):
            self.assertEqual(chinese("Try our tools"), "")
        with (
            patch(
                "directory.translation._translate",
                side_effect=RuntimeError("unavailable"),
            ),
            self.assertLogs("directory.translation", level="WARNING"),
        ):
            self.assertEqual(chinese("Try our tools"), "")


@override_settings(DEMO_MODE=False)
class TranslationPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="staff", is_staff=True)
        self.client.force_login(self.user)
        self.project = Project.objects.create(pk=1, full_name="org/example")
        cache.clear()
        self.addCleanup(cache.clear)

    @patch(
        "directory.translation._translate", return_value=["测试 <script>内容</script>"]
    )
    def test_original_then_escaped_translation_in_catalog_saved_and_detail(
        self, translate
    ):
        self.project.description = "Build <fast> tools"
        self.project.save()
        Bookmark.objects.create(project=self.project, user=self.user)
        Project.objects.create(
            pk=2, full_name="org/chinese", description="用 Go 开发的工具"
        )
        for url in ("/", "/?saved=1", "/projects/1/"):
            response = self.client.get(url)
            self.assertContains(
                response, "译文：测试 &lt;script&gt;内容&lt;/script&gt;", count=1
            )
            self.assertLess(
                response.content.index(b"Build &lt;fast&gt; tools"),
                response.content.index("译文：".encode()),
            )
        self.assertNotContains(self.client.get("/projects/2/"), "译文：")
        self.assertNotContains(self.client.get("/projects.csv"), "译文：")
        translate.assert_called_once()

    @patch(
        "directory.translation._translate",
        side_effect=lambda parts: ["中文说明"] * len(parts),
    )
    def test_operator_only_and_private_messages_are_not_cached(self, translate):
        now = timezone.now()
        campaign = Campaign.objects.create(
            owner=self.user,
            title="Developer interviews",
            purpose="Share your thoughts.",
            slug="talk",
            ends_at=now + timedelta(days=1),
        )
        campaign.projects.add(self.project)
        entry = Registration.objects.create(
            member=Member.objects.create(github_id=7),
            campaign=campaign,
            project=self.project,
            expires_at=campaign.ends_at,
            verified_at=now,
            confirmed_at=now,
        )
        Invitation.objects.create(
            registration=entry,
            message="Can we meet?",
            reply="Yes please!",
            replied_at=now,
        )
        self.assertContains(self.client.get("/campaigns/"), "译文：中文说明", count=2)
        for _ in range(2):
            self.assertContains(
                self.client.get(f"/campaigns/{campaign.pk}/"), "译文：中文说明", count=4
            )
        self.assertEqual(translate.call_count, 6)
        self.assertNotContains(self.client.get(campaign.get_absolute_url()), "译文：")
