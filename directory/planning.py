"""Due plans and small resumable units of work for the existing single worker."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from .models import Project, SyncJob, SyncPlan, Workspace
from .quota import PauseSync, SyncError
from .sync import REPO, UnavailableProject, _eligible, _GitHub, _json, _metadata, _readme

LIVE = ("queued", "running", "waiting")


def due_after(plan, now):
    if plan.cadence == "interval":
        return now + timedelta(minutes=plan.interval)
    zone = ZoneInfo(plan.zone)
    day = now.astimezone(zone).date()
    target = datetime.combine(day, plan.at, zone)
    if target.astimezone(UTC) <= now:
        target += timedelta(days=1)
    return target.astimezone(UTC)


@transaction.atomic
def enqueue(pk, now=None):
    plan = SyncPlan.objects.select_for_update().select_related("owner").get(pk=pk)
    scheduled = now is not None
    if scheduled and (not plan.enabled or not plan.next_run or plan.next_run > now):
        return False
    if not plan.owner.is_active:
        return False
    slot = plan.next_run if scheduled else None
    if scheduled:
        plan.next_run = due_after(plan, now)
        plan.save(update_fields=["next_run"])
    if plan.jobs.filter(status__in=LIVE).exists():
        return False
    try:
        with transaction.atomic():
            SyncJob.objects.create(
                plan=plan,
                scheduled_at=slot,
                user=plan.owner,
                mode=plan.mode,
                query=plan.query or plan.keywords,
                limit=plan.limit,
                min_stars=plan.min_stars,
            )
    except IntegrityError:
        return False
    return True


def tick():
    now = timezone.now()
    if not settings.DEMO_MODE:
        SyncPlan.objects.filter(enabled=True).filter(
            Q(owner__is_active=False) | Q(owner__is_staff=False)
        ).update(enabled=False, next_run=None)
    SyncJob.objects.filter(
        plan__isnull=False, status="running", touched_at__lt=now - timedelta(minutes=5)
    ).update(status="queued", result="进程中断，正在恢复进度")
    for pk in list(
        SyncPlan.objects.filter(enabled=True, owner__is_active=True, next_run__lte=now).values_list(
            "pk", flat=True
        )[:25]
    ):
        enqueue(pk, now)


def next_job():
    now = timezone.now()
    eligible = SyncJob.objects.filter(Q(status="queued") | Q(status="waiting", resume_at__lte=now))
    # New interactive jobs take priority over a continuation. Rotate scheduled work.
    job = eligible.order_by(F("touched_at").asc(nulls_first=True), "pk").first()
    if not job:
        return None
    updates = dict(status="running", touched_at=now, started_at=job.started_at or now, resume_at=None)
    if eligible.filter(pk=job.pk).update(**updates):
        for field, value in updates.items():
            setattr(job, field, value)
        return job


def _window(plan, now):
    start = now - timedelta(days=plan.days)
    if plan.through:
        start = max(start, plan.through - timedelta(minutes=15))
    stamp = int(now.timestamp())
    return {"until": stamp, "parts": [[int(start.timestamp()), stamp, plan.min_stars, None]], "page": 1}


def _iso(stamp):
    return datetime.fromtimestamp(stamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _page(plan, cursor, client):
    """Fetch at most one page. Split overfull queries before advancing the watermark."""
    lo, hi, stars, maximum = cursor["parts"][0]
    bounds = f"{stars}..{maximum}" if maximum is not None else f">={stars}"
    terms = [
        plan.keywords,
        f"stars:{bounds}",
        "archived:false is:public fork:false",
        f"pushed:{_iso(lo)}..{_iso(hi)}",
    ]
    if plan.query:
        terms.append("topic:" + plan.query)
    if plan.language:
        terms.append(f'language:"{plan.language}"')
    result = _json(
        client.fetch(
            "/search/repositories",
            params={
                "q": " ".join(terms).strip(),
                "page": cursor["page"],
                "per_page": 100,
                "sort": "stars",
                "order": "desc",
            },
        )
    )
    items = result.get("items")
    if result.get("incomplete_results") or not isinstance(items, list):
        raise SyncError("搜索结果不完整，未推进搜索窗口。")
    total = result.get("total_count", 0)
    if total > 1000:
        if lo < hi:
            middle = (lo + hi) // 2
            parts = [[middle + 1, hi, stars, maximum], [lo, middle, stars, maximum]]
        else:
            top = (
                maximum
                if maximum is not None
                else max((x.get("stargazers_count", 0) for x in items), default=0)
            )
            if top <= stars:
                raise SyncError("同一时刻及 Stars 分组超过 1,000 条，未覆盖全部结果，请缩小主题范围。")
            middle = (stars + top) // 2
            parts = [[lo, hi, middle + 1, top], [lo, hi, stars, middle]]
        cursor["parts"][:1] = parts
        cursor["page"] = 1
        return
    targets = {}
    for item in items:
        if (
            isinstance(item, dict)
            and isinstance(item.get("id"), int)
            and 0 < item["id"] < 2**63
            and REPO.fullmatch(item.get("full_name") or "")
            and _eligible(item)
        ):
            targets[item["id"]] = item["full_name"]
    cursor["pending"] = list(targets.items())
    if len(items) == 100 and cursor["page"] < 10 and (not total or total > cursor["page"] * 100):
        cursor["page"] += 1
    else:
        cursor["parts"].pop(0)
        cursor["page"] = 1


def _load_batch(plan, now):
    qs = Project.objects.filter(active=True, sample=False)
    if plan.mode == "sources":
        qs = qs.filter(Q(sources_at=None) | Q(sources_at__lt=now - timedelta(days=7)))
        field = "sources_at"
    else:
        qs = qs.filter(
            Q(synced_at=None) | Q(synced_at__lt=now.replace(hour=0, minute=0, second=0, microsecond=0))
        )
        field = "synced_at"
    return list(
        qs.order_by(F(field).asc(nulls_first=True), "pk").values_list("pk", "full_name")[: plan.limit]
    )


def _summary(p):
    result = f"检查 {p['seen']} · 新增 {p['added']} · 更新 {p['updated']} · 跳过 {p['skipped']} · 入口 +{p['links']} · 失败 {p['failed']}"
    return result + ("；" + p["error"] if p.get("error") else "")


def _unit(plan, p, client, now, config):
    """A page, metadata or README. A restart after metadata resumes at the README."""
    topic = plan.mode == "topic"
    cursor = p["cursor"]
    if not p.get("readme") and cursor.get("readme"):
        p["readme"] = cursor.pop("readme")
    if not p.get("readme") and cursor.get("retry_readmes") and p["seen"] < plan.limit:
        p["readme"] = cursor["retry_readmes"].pop(0)
        p["seen"] += 1
    if p.get("readme"):
        project = Project.objects.filter(pk=p["readme"], active=True, sample=False).first()
        if project:
            # After a long pause a project may have been renamed or made private.
            if not project.synced_at or project.synced_at < now - timedelta(minutes=5):
                _metadata(client, project.full_name, project.pk)
                return
            p["links"] += _readme(client, project)
        cursor.get("attempts", {}).pop(f"readme:{p['readme']}", None)
        p.pop("readme")
        return
    if not cursor.get("pending"):
        if topic and cursor["parts"] and p["seen"] < plan.limit:
            _page(plan, cursor, client)
            return
        return "done"
    if p["seen"] >= plan.limit:
        return "done"
    uid, name = cursor["pending"][0]
    existing = Project.objects.filter(pk=uid, active=True, sample=False).first()
    if not topic and not existing:
        p["skipped"] += 1
    elif topic and existing:
        p["skipped"] += 1
        if plan.readmes and not existing.sources_at:
            p["readme"] = uid
    elif topic and plan.day_count >= plan.daily_limit:
        return "本日新增已达上限，保留剩余候选"
    elif topic and Project.objects.filter(active=True, sample=False).count() >= config.pool_limit:
        return "项目池已满，保留剩余候选"
    elif plan.mode == "sources":
        # Recheck visibility and identity before loading a possibly renamed README.
        project = _metadata(client, name, uid)
        p["updated"] += 1
        p["readme"] = project.pk
    else:
        project = _metadata(client, name, uid)
        if existing:
            p["updated"] += 1
        else:
            p["added"] += 1
            plan.day_count += 1
        if plan.readmes and topic:
            p["readme"] = project.pk
    cursor["pending"].pop(0)
    cursor.get("attempts", {}).pop(f"project:{uid}", None)
    p["seen"] += 1


def run_slice(job):
    plan = job.plan
    now = timezone.now()
    day = now.astimezone(ZoneInfo(plan.zone)).date()
    if day != plan.count_day:
        plan.count_day, plan.day_count = day, 0
    p = job.progress
    if not p:
        p.update(seen=0, added=0, updated=0, links=0, skipped=0, failed=0, core=0, search=0)
        p["cursor"] = (
            (plan.cursor or _window(plan, now))
            if plan.mode == "topic"
            else {"pending": _load_batch(plan, now)}
        )
    config = Workspace.current()
    status, reason, until = "queued", "", None
    completed = False
    with _GitHub() as client:
        client.reserve = config.reserve
        try:
            if not plan.owner.is_active or (not plan.owner.is_staff and not settings.DEMO_MODE):
                raise PauseSync("计划负责人已无操作权限。")
            reason = _unit(plan, p, client, now, config)
            p["pauses"] = 0
            if reason:
                status = (
                    ("partial" if p["added"] + p["updated"] else "failed") if p["failed"] else "success"
                )
                if reason == "done":
                    completed = True
                    reason = ""
        except PauseSync as exc:
            reason = str(exc)
            if exc.until:
                p["pauses"] = p.get("pauses", 0) + 1
                until = max(
                    exc.until, now + timedelta(seconds=min(3600, 60 * 2 ** min(6, p["pauses"] - 1)))
                )
                status = "waiting" if p["pauses"] <= 8 else "failed"
            else:
                status = "failed"
        except SyncError as exc:
            cursor = p["cursor"]
            if not p.get("readme") and not cursor.get("pending"):
                status, reason = "failed", str(exc)
            else:
                p["failed"] += 1
                if p.get("readme"):
                    uid = p.pop("readme")
                    name = Project.objects.filter(pk=uid).values_list("full_name", flat=True).first()
                    key, queue, item = f"readme:{uid}", "retry_readmes", uid
                else:
                    uid, name = cursor["pending"].pop(0)
                    p["seen"] += 1
                    key, queue, item = f"project:{uid}", "retry", [uid, name]
                p["error"] = f"{name}：{exc}"
                if plan.mode == "topic":
                    attempts = cursor.setdefault("attempts", {})
                    attempts[key] = attempts.get(key, 0) + 1
                    if isinstance(exc, UnavailableProject) or attempts[key] >= 3:
                        del attempts[key]
                        p["error"] += " 本窗口不再重试。"
                    else:
                        p.setdefault(queue, []).append(item)
        for key, value in client.usage.items():
            p[key] += value
    end = timezone.now()
    with transaction.atomic():
        current = SyncPlan.objects.select_for_update().get(pk=plan.pk)
        if not SyncJob.objects.filter(pk=job.pk, status="running", touched_at=job.touched_at).exists():
            return
        current.count_day, current.day_count = plan.count_day, plan.day_count
        current.last_run = job.started_at
        if status not in LIVE and plan.mode == "topic":
            cursor = p["cursor"]
            if p.get("retry"):
                cursor.setdefault("pending", []).extend(p["retry"])
            if p.get("readme"):
                cursor["readme"] = p["readme"]
            if p.get("retry_readmes"):
                cursor.setdefault("retry_readmes", []).extend(p["retry_readmes"])
            if (
                cursor.get("pending")
                or cursor.get("parts")
                or cursor.get("readme")
                or cursor.get("retry_readmes")
            ):
                current.cursor = cursor
                if not reason:
                    reason = "保留进度，下轮继续"
            elif completed:
                current.through = datetime.fromtimestamp(cursor["until"], UTC)
                current.cursor = {}
        if status not in LIVE:
            p.pop("cursor", None)
            p.pop("retry", None)
            p.pop("retry_readmes", None)
        current.save(update_fields=["last_run", "count_day", "day_count", "through", "cursor"])
        SyncJob.objects.filter(pk=job.pk).update(
            status=status,
            progress=p,
            touched_at=end,
            resume_at=until,
            result=_summary(p) + ("；" + reason if reason else ""),
            finished_at=None if status in LIVE else end,
        )
