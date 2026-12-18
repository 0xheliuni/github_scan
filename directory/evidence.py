"""Evidence from GitHub only. No network access to links embedded in Markdown."""

import re

from django.db import transaction
from django.db.models import F, Value
from django.db.models.functions import Concat
from django.utils import timezone

from .models import CommunityLink, ReviewLog, Workspace

RULE = "repository-discussions/v1"
PURPOSE = "仓库公开讨论区（仅确认归属，不代表允许推广）"


def preview():
    return CommunityLink.objects.filter(
        project__active=True,
        project__sample=False,
        project__discussions=True,
        source_kind="github",
        status="pending",
        platform="discussions",
        kind="forum",
        missing=False,
        url=Concat(Value("https://github.com/"), F("project__full_name"), Value("/discussions")),
    )


def log(link, rule, reason):
    ReviewLog.objects.create(
        link=link, status=link.status, rule=rule, purpose=reason, source_sha=link.source_sha
    )


def stale(link, reason, missing):
    if link.status != "rejected":
        link.status = "stale"
        link.checked_at = None
    link.automatic = False
    link.missing = missing
    link.evidence_at = timezone.now()
    link.save()
    log(link, "source-change/v1", reason)


def approve(link):
    link.status = "approved"
    link.purpose = PURPOSE
    link.automatic = True
    link.checked_at = timezone.now()
    link.reviewer = None
    link.save()
    log(link, RULE, PURPOSE)


@transaction.atomic
def apply_rule(undo=False):
    config = Workspace.objects.select_for_update().get(pk=1)
    if undo:
        config.auto_review = False
        config.save(update_fields=["auto_review"])
        rows = CommunityLink.objects.filter(automatic=True, status="approved")
    elif config.auto_review:
        rows = preview()
    else:
        return 0
    count = 0
    for link in rows.select_for_update().order_by("pk"):
        if undo:
            link.status = "pending"
            link.automatic = False
            link.checked_at = None
            link.save()
            log(link, "undo/v1", "撤销自动核验，需人工确认")
        else:
            approve(link)
        count += 1
    return count


def discussions(project):
    url = project.github + "/discussions"
    old = project.links.select_for_update().filter(source_kind="github", missing=False)
    if project.discussions:
        old = old.exclude(url=url)
    for link in old:
        stale(link, "仓库改名或已关闭讨论区", True)
    if not project.discussions:
        return
    link, _ = CommunityLink.objects.select_for_update().get_or_create(
        project=project,
        url=url,
        defaults={
            "source_kind": "github",
            "source_url": project.github,
            "platform": "discussions",
            "kind": "forum",
        },
    )
    if link.source_kind == "manual":
        return
    if link.source_kind != "github" and link.platform != "discussions":
        return
    link.source_kind = "github"
    link.source_url = project.github
    link.excerpt = f"{project.full_name} · GitHub 仓库 ID {project.pk} · has_discussions = true"
    link.evidence_at = timezone.now()
    link.source_sha = ""
    if link.missing and link.status == "stale":
        link.status = "pending"
    link.missing = False
    if link.status == "pending" and Workspace.current().auto_review:
        approve(link)
    else:
        link.save()


def snippet(text):
    text = re.sub(r"https?://\S+|\S+@\S+|<[^>]*>", " ", text)
    return " ".join(text.replace("\0", "").split())[:350]
