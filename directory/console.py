import csv
import uuid
from datetime import timedelta
from functools import wraps
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import BigIntegerField, Exists, F, Max, OuterRef, Q, Subquery
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST, require_safe

from signups import services
from signups.models import Campaign, Member, Registration

from .contributors import Explorer
from .discovery import CONTACT_STATES, Discovery, roster_status
from .forms import CampaignForm, LinkForm, SyncForm
from .models import (
    KINDS,
    PLATFORMS,
    STATES,
    Bookmark,
    CommunityLink,
    Project,
    ReviewLog,
    Snapshot,
    SyncJob,
    Workspace,
)
from .sync import SyncError


def operator(view):
    @wraps(view)
    @never_cache
    def wrapped(request, *args, **kwargs):
        if settings.DEMO_MODE:
            if request.META.get("REMOTE_ADDR") not in ("127.0.0.1", "::1"):
                raise PermissionDenied
            request.operator = get_object_or_404(get_user_model(), username="local-demo")
        else:
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not request.user.is_staff or not request.user.is_active:
                raise PermissionDenied
            request.operator = request.user
        return view(request, *args, **kwargs)

    return wrapped


def approved():
    return Q(status="approved", checked_at__gt=timezone.now() - timedelta(days=30))


def to_review():
    return Q(status="pending") | (Q(status__in=["approved", "stale"]) & ~approved())


def page(request, name, title, section=None, **context):
    active_links = CommunityLink.objects.filter(project__active=True)
    busy = SyncJob.objects.filter(status__in=["queued", "running"]).count()
    return render(
        request,
        f"directory/{name}.html",
        {
            "demo": settings.DEMO_MODE,
            "show_translation": Workspace.current().translate,
            "title": title,
            "section": section or name,
            "pending": active_links.filter(to_review()).count(),
            "busy": busy,
            "approved_count": active_links.filter(approved()).count(),
            "platforms": PLATFORMS,
            "kinds": KINDS,
            **context,
        },
    )


def filtered_projects(request):
    params = request.GET
    today = timezone.now().date()
    samples = Snapshot.objects.filter(project_id=OuterRef("pk"))
    channels = CommunityLink.objects.filter(approved(), project_id=OuterRef("pk"))
    bookmarks = Bookmark.objects.filter(user=request.operator, project_id=OuterRef("pk"))
    qs = (
        Project.objects.filter(active=True)
        .annotate(
            today_stars=Subquery(
                samples.filter(day=today).values("stars")[:1], output_field=BigIntegerField()
            ),
            previous_stars=Subquery(
                samples.filter(day=today - timedelta(days=7)).values("stars")[:1],
                output_field=BigIntegerField(),
            ),
            saved=Exists(bookmarks),
        )
        .annotate(growth=F("today_stars") - F("previous_stars"))
    )
    if query := params.get("q", "").strip()[:120]:
        qs = qs.filter(
            Q(full_name__icontains=query) | Q(description__icontains=query) | Q(topics__icontains=query)
        )
    if lang := params.get("language"):
        qs = qs.filter(language=lang)
    if platform := params.get("platform"):
        qs = qs.filter(Exists(channels.filter(platform=platform)))
    if params.get("saved"):
        qs = qs.filter(Exists(bookmarks))
    for key in ("min_stars", "days"):
        value = params.get(key, "")
        if value.isascii() and value.isdecimal() and len(value) <= 9:
            if key == "min_stars":
                qs = qs.filter(stars__gte=int(value))
            elif int(value) <= 3650:
                qs = qs.filter(pushed_at__gte=timezone.now() - timedelta(days=int(value)))
    if params.get("sort") == "new":
        qs = qs.filter(discovered_at__date=today).order_by("-discovered_at", "pk")
    elif params.get("sort") == "growth":
        qs = qs.filter(growth__isnull=False).order_by("-growth", "-stars", "id")
    else:
        qs = qs.order_by("-stars", F("pushed_at").desc(nulls_last=True), "id")
    return qs.prefetch_related("links")


def decorate(rows):
    for p in rows:
        p.verified = [link for link in p.links.all() if link.state == "approved"]
        p.waiting = sum(link.state in ("pending", "stale") for link in p.links.all())


@operator
@require_safe
def projects(request):
    entries = filtered_projects(request)
    pager = Paginator(entries, 10).get_page(request.GET.get("page"))
    decorate(pager.object_list)
    active = Project.objects.filter(active=True)
    totals = active.aggregate(latest=Max("synced_at"))
    saved = bool(request.GET.get("saved"))
    return page(
        request,
        "projects",
        "我的收藏" if saved else "项目发现",
        "saved" if saved else "projects",
        rows=pager,
        latest=totals["latest"],
        project_count=active.count(),
        match_count=Registration.objects.eligible()
        .filter(campaign__owner=request.operator)
        .values("member_id")
        .distinct()
        .count(),
        saved=saved,
        languages=active.exclude(language="")
        .values_list("language", flat=True)
        .order_by("language")
        .distinct(),
        available={
            link.platform: link.label
            for link in CommunityLink.objects.filter(approved(), project__active=True)
            .only("platform")
            .order_by("platform")
        },
    )


def csv_safe(value):
    if isinstance(value, int):
        return value
    text = str(value)
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def public_forum(link):
    # Exclude even misclassified invitations and signed URLs from directory exports.
    if (
        link.state != "approved"
        or link.kind != "forum"
        or link.platform not in {"forum", "discussions", "discourse", "reddit"}
    ):
        return False
    for url in (link.url, link.source_url):
        parts = urlsplit(url)
        host = parts.hostname or ""
        if (
            parts.scheme != "https"
            or parts.query
            or parts.fragment not in ("", "readme")
            or any(s in url.lower() for s in ("@", "%40", "/invite", "/join", "token="))
            or any(
                host == d or host.endswith("." + d)
                for d in ("discord.gg", "discord.com", "t.me", "matrix.to", "slack.com")
            )
        ):
            return False
    return True


@operator
@require_safe
def export_csv(request):
    response = HttpResponse(
        content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="repoatlas.csv"'},
    )
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(
        [
            "项目",
            "数据类型",
            "编程语言",
            "Stars",
            "7天净增",
            "最近推送 (UTC)",
            "公共社区页面",
            "用途",
            "来源",
            "核验时间 (UTC)",
        ]
    )
    for p in filtered_projects(request).iterator(chunk_size=100):
        links = [link for link in p.links.all() if public_forum(link)]
        for link in links or [None]:
            writer.writerow(
                map(
                    csv_safe,
                    [
                        p.full_name,
                        "示例" if p.sample else "同步",
                        p.language,
                        p.stars,
                        p.growth if p.growth is not None else "",
                        p.pushed_at or "",
                        link.url if link else "",
                        link.purpose if link else "",
                        link.source_url if link else "",
                        link.checked_at if link else "",
                    ],
                )
            )
    return response


@operator
@require_safe
def project(request, pk):
    p = get_object_or_404(Project, pk=pk, active=True)
    p.saved = Bookmark.objects.filter(project=p, user=request.operator).exists()
    snaps = list(p.snapshots.order_by("-day")[:14])[::-1]
    if snaps:
        minimum, maximum = min(s.stars for s in snaps), max(s.stars for s in snaps)
        for s in snaps:
            s.height = 18 + round(82 * (s.stars - minimum) / max(1, maximum - minimum))
    return page(
        request,
        "project",
        p.full_name,
        "projects",
        p=p,
        snapshots=snaps,
        links=p.links.order_by("status", "platform"),
    )


def _page_index(request, key, maximum=10000):
    value = request.GET.get(key, "1")
    if not (value.isascii() and value.isdecimal() and len(value) <= 5 and 1 <= int(value) <= maximum):
        raise Http404
    return int(value)


def _roster(client, project, index):
    people, more = client.people(project.pk, project.full_name, index)
    blocked = set(
        Member.objects.filter(
            github_id__in=[item["id"] for item in people], do_not_contact=True
        ).values_list("github_id", flat=True)
    )
    return [item for item in people if item["id"] not in blocked], more


def _person(people, uid):
    for position, item in enumerate(people):
        if item["id"] == uid:
            return position, item
    raise Http404("此页未找到该贡献者，请返回贡献者列表。")


@operator
@require_POST
def check_contributor(request, pk, uid):
    """A single roster status, or one bounded step within a verified work list."""
    project = get_object_or_404(Project, pk=pk, active=True, sample=False)
    index = _page_index(request, "page")
    scope = request.POST.get("scope", "profile")
    if scope not in ("profile", "owned", "merged"):
        raise Http404
    merged = scope == "merged"
    repo_page = _page_index(request, "repo_page", 50 if merged else 10000)
    with Explorer() as client:
        client.reserve = Workspace.current().reserve
        try:
            people, _ = _roster(client, project, index)
        except SyncError as exc:
            return JsonResponse({"error": str(exc), "paused": True})
        _, person = _person(people, uid)
        info = Discovery(client, person)
        data = {}
        if scope != "profile" and info.profile and not info.paused and info.restriction != "all":
            exclude = project.full_name if merged and request.GET.get("others") == "1" else ""
            repos, more, checked = info.repositories(
                merged, repo_page, exclude, advance=True, automatic=request.POST.get("auto") == "1"
            )
            data.update(
                checked=checked,
                total=len(repos),
                more=more,
                html=render_to_string("directory/project_socials.html", {"extras": info.extras}),
            )
        return JsonResponse(
            {
                **data,
                "state": info.status,
                "badge": CONTACT_STATES[info.status],
                "error": "；".join(info.errors),
                "paused": info.paused,
                "quota": cache.get("atlas:core-quota", ""),
            }
        )


@operator
@require_safe
def contributors(request, pk, uid=None):
    p = get_object_or_404(Project, pk=pk, active=True, sample=False)
    index = _page_index(request, "page")
    selected = request.GET.get("contact", "")
    context = {"p": p, "index": index, "selected": selected if selected in CONTACT_STATES else ""}
    with Explorer() as client:
        try:
            people, more = _roster(client, p, index)
        except SyncError as exc:
            return page(request, "contributors", "项目贡献者", "projects", error=str(exc), **context)
        if uid is None:
            return page(
                request,
                "contributors",
                "项目贡献者",
                "projects",
                people=list(roster_status(people)),
                states=CONTACT_STATES,
                more=more,
                quota=cache.get("atlas:core-quota"),
                **context,
            )
        # Only user IDs in this project's actual contributor page can be checked.
        position, person = _person(people, uid)
        context["authorized"] = (
            Registration.objects.eligible()
            .filter(member__github_id=uid, campaign__owner=request.operator, project=p)
            .select_related("campaign", "invitation")
        )
        if context["selected"]:
            people = [
                item
                for item in roster_status(people)
                if item["id"] == uid or item["state"] == context["selected"]
            ]
            position, _ = _person(people, uid)
        context.update(
            person=person,
            previous=people[position - 1] if position else None,
            following=people[position + 1] if position + 1 < len(people) else None,
        )
        merged = request.GET.get("tab") == "merged"
        repo_page = _page_index(request, "repo_page", 50 if merged else 10000)
        info = Discovery(client, person)
        if info.profile:
            exclude = p.full_name if merged and request.GET.get("others") == "1" else ""
            repos, has_next, _ = info.repositories(
                merged, repo_page, exclude, inspect=request.GET.get("inspect", "")
            )
            context.update(
                profile=info.profile,
                readme=info.readme,
                restriction=info.restriction,
                repos=repos,
                repo_page=repo_page,
                merged=merged,
                others=bool(exclude),
                has_next=has_next,
                contacts=info.links,
                extras=info.extras,
                paused=info.paused,
            )
    return page(
        request,
        "contributor",
        "@" + person["login"],
        "projects",
        errors=info.errors,
        quota=cache.get("atlas:core-quota"),
        **context,
    )


@operator
@require_POST
def bookmark(request, pk):
    obj = get_object_or_404(Project, pk=pk, active=True)
    if request.POST.get("save") == "1":
        Bookmark.objects.get_or_create(project=obj, user=request.operator)
    else:
        Bookmark.objects.filter(project=obj, user=request.operator).delete()
    if request.POST.get("detail"):
        return redirect("project", pk)
    query = request.GET.urlencode()
    return redirect("/" + ("?" + query if query else ""))


@operator
@require_POST
def add_link(request, pk):
    p = get_object_or_404(Project, pk=pk, active=True)
    form = LinkForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        del data["project_channel"]
        if data.get("team_email"):
            source = (urlsplit(data["source_url"]).hostname or "").lower().removeprefix("www.")
            homepage = (urlsplit(p.homepage).hostname or "").lower().removeprefix("www.")
            if not homepage or (source != homepage and not source.endswith("." + homepage)):
                messages.error(request, "请使用该项目已登记官网的合作说明页作为来源。")
                return redirect("project", pk)
        _, created = CommunityLink.objects.get_or_create(
            project=p, url=data.pop("url"), defaults={**data, "source_kind": "manual"}
        )
        messages.info(request, "已加入审核队列。" if created else "该项目已经收录此入口。")
    else:
        messages.error(
            request,
            form.non_field_errors()[0]
            if form.non_field_errors()
            else "请确认入口和来源有效，并注明用途。",
        )
    return redirect("project", pk)


@operator
@require_safe
def reviews(request):
    state = request.GET.get("state", "pending")
    qs = CommunityLink.objects.filter(project__active=True).select_related("project")
    if state == "approved":
        qs = qs.filter(approved())
    elif state == "rejected":
        qs = qs.filter(status="rejected")
    else:
        qs = qs.filter(to_review())
    if q := request.GET.get("q", "").strip()[:120]:
        qs = qs.filter(Q(project__full_name__icontains=q) | Q(platform__icontains=q))
    rows = Paginator(qs.order_by("-updated_at", "pk"), 12).get_page(request.GET.get("page"))
    return page(request, "reviews", "入口审核", rows=rows, state=state)


@operator
@require_POST
@transaction.atomic
def review(request, pk):
    link = get_object_or_404(CommunityLink.objects.select_for_update(), pk=pk, project__active=True)
    purpose = request.POST.get("purpose", "").strip()
    decision = request.POST.get("status", "")
    if link.updated_at.isoformat() != request.POST.get("version"):
        messages.error(request, "入口信息有变化，请根据最新来源重新审核。")
    elif link.missing and decision == "approved":
        messages.error(request, "来源已移除，需先重新核实有效出处。")
    elif decision not in ("approved", "rejected") or not (1 <= len(purpose) <= 160):
        messages.error(request, "请填写用途后选择审核结果。")
    else:
        link.status, link.purpose, link.reviewer, link.checked_at = (
            decision,
            purpose,
            request.operator,
            timezone.now(),
        )
        link.automatic = False
        link.save()
        ReviewLog.objects.create(
            link=link,
            reviewer=request.operator,
            status=decision,
            purpose=purpose,
            source_sha=link.source_sha,
        )
        messages.success(request, f"{link.label} · {STATES[decision]}")
    if request.POST.get("detail"):
        return redirect("project", link.project_id)
    return redirect("/reviews/?" + request.GET.urlencode())


@operator
def jobs(request):
    if request.method == "POST":
        form = SyncForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():
                    SyncJob.objects.create(user=request.operator, **form.cleaned_data)
                messages.success(request, "已提交同步任务。此页将自动更新。")
            except IntegrityError:
                messages.info(request, "相同任务已排队或正在执行。")
        else:
            messages.error(request, " ".join(msg for msgs in form.errors.values() for msg in msgs))
        return redirect("jobs")
    return page(
        request, "jobs", "同步任务", jobs=SyncJob.objects.select_related("plan").order_by("-id")[:40]
    )


@operator
def campaigns(request):
    if request.method == "POST":
        form = CampaignForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            with transaction.atomic():
                c = Campaign.objects.create(
                    title=data["title"],
                    purpose=data["purpose"],
                    owner=request.operator,
                    slug=uuid.uuid4().hex[:14],
                    ends_at=data["days"],
                )
                c.projects.set(data["projects"])
            return redirect("campaign", c.pk)
        messages.error(request, "请填写活动名称、用途、有效天数，并至少选择一个项目。")
        return redirect("campaigns")
    items = Campaign.objects.filter(owner=request.operator).prefetch_related("projects").order_by("-id")
    for c in items:
        c.match_count = c.registrations.eligible().count()
    return page(
        request,
        "campaigns",
        "合作活动",
        campaigns=items,
        projects=Project.objects.filter(active=True, sample=settings.DEMO_MODE).order_by("full_name"),
    )


@operator
def campaign(request, pk):
    c = get_object_or_404(Campaign, pk=pk, owner=request.operator)
    if request.method == "POST":
        if request.POST.get("close") == "1":
            c.active = False
            c.save(update_fields=["active"])
            from signups.delivery import cancel_pending

            cancel_pending(c.registrations.all(), "活动已结束")
            messages.info(request, "活动已结束，邀请入口已停用。")
        return redirect("campaign", c.pk)
    records = c.registrations.eligible().select_related("project", "invitation").order_by("-pk")
    markets = list(records.values_list("region", flat=True).order_by("region").distinct())
    languages = list(records.values_list("language", flat=True).order_by("language").distinct())
    for key in ("language", "region", "channel"):
        if value := request.GET.get(key):
            records = records.filter(**{key: value})
    channels = dict(Registration.CHANNELS)
    channels.update(inbox="站内信", email="邮件 + 站内信")
    return page(
        request,
        "campaign",
        c.title,
        "campaigns",
        c=c,
        markets=markets,
        languages=languages,
        channels=channels,
        confirmations=c.registrations.pending_social().filter(bot__isnull=True).order_by("-pk"),
        rows=Paginator(records, 15).get_page(request.GET.get("page")),
    )


@operator
@require_POST
@sensitive_post_parameters("message")
def send_invite(request, pk):
    row = get_object_or_404(Registration, pk=pk, campaign__owner=request.operator)
    try:
        from signups.delivery import compose, send_next

        if request.POST.get("grant", row.consent_at.isoformat()) != row.consent_at.isoformat():
            raise ValidationError("报名偏好已变更，请刷新后重新核对。")
        if row.deliveries.filter(purpose="invite", state="draft").exists():
            messages.info(request, "已有草稿，请核对并确认后再发送。")
            return redirect("compose", pk)
        item = compose(
            request.operator,
            row.pk,
            request.POST.get("message", ""),
            timezone.now(),
            row.bot,
            ready=True,
            consent=row.consent_at,
        )
        if row.channel == "inbox" or settings.DEMO_MODE:
            send_next(only=item.pk)
        messages.success(request, "邀请已提交。")
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    return redirect("campaign", row.campaign_id)


@operator
@require_POST
@sensitive_post_parameters("reference", "observed")
def confirm_social(request, pk):
    row = get_object_or_404(Registration, pk=pk, campaign__owner=request.operator)
    try:
        services.confirm_social(
            request.operator,
            pk,
            request.POST.get("reference", "").strip(),
            request.POST.get("observed", "").strip(),
        )
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, f"报名 #{pk} 的社交渠道已核验。")
    return redirect("campaign", row.campaign_id)


@operator
@require_POST
def reveal_social(request, pk):
    row = get_object_or_404(Registration, pk=pk, campaign__owner=request.operator)
    if request.POST.get("confirm") != "yes":
        raise PermissionDenied
    try:
        value = services.reveal_social(request.operator, pk)
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return redirect("campaign", row.campaign_id)
    return page(request, "disclosure", "单次查看", "campaigns", contact=value, row=row)
