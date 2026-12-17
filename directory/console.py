import csv
import uuid
from datetime import timedelta
from functools import wraps
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import BigIntegerField, Exists, F, Max, OuterRef, Q, Subquery
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST, require_safe

from signups import services
from signups.models import Campaign, Registration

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
)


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
    if params.get("sort") == "growth":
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
        _, created = CommunityLink.objects.get_or_create(
            project=p, url=data.pop("url"), defaults={**data, "source_kind": "manual"}
        )
        messages.info(request, "已加入审核队列。" if created else "该项目已经收录此入口。")
    else:
        messages.error(request, "请确认入口及来源都是有效的 HTTPS 项目页面，并注明用途。")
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
    elif decision not in ("approved", "rejected") or not (1 <= len(purpose) <= 160):
        messages.error(request, "请填写用途后选择审核结果。")
    else:
        link.status, link.purpose, link.reviewer, link.checked_at = (
            decision,
            purpose,
            request.operator,
            timezone.now(),
        )
        link.save()
        ReviewLog.objects.create(link=link, reviewer=request.operator, status=decision, purpose=purpose)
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
    return page(request, "jobs", "同步任务", jobs=SyncJob.objects.order_by("-id")[:40])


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
        confirmations=c.registrations.pending_social().order_by("-pk"),
        rows=Paginator(records, 15).get_page(request.GET.get("page")),
    )


@operator
@require_POST
def send_invite(request, pk):
    row = get_object_or_404(Registration, pk=pk, campaign__owner=request.operator)
    try:
        services.invite(request.operator, row.pk, request.POST.get("message", ""))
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
