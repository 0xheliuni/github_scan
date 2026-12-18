from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import (
    require_http_methods,
    require_POST,
    require_safe,
)

from signups.services import seal

from . import evidence, planning, quota
from .console import operator, page
from .contributors import Explorer
from .forms import PlanForm
from .models import (
    ApiWindow,
    GitHubAccess,
    Project,
    ReviewLog,
    SyncJob,
    SyncPlan,
    Workspace,
)


def administrator(request):
    return settings.DEMO_MODE or request.operator.is_superuser


def own_plans(request):
    return (
        SyncPlan.objects.all()
        if administrator(request)
        else SyncPlan.objects.filter(owner=request.operator)
    )


@operator
@require_safe
def plans(request):
    rows = list(own_plans(request).select_related("owner").order_by("-enabled", "next_run", "-pk"))
    jobs = {j.plan_id: j for j in SyncJob.objects.filter(status__in=planning.LIVE, plan__isnull=False)}
    for row in rows:
        row.live = jobs.get(row.pk)
        if row.next_run:
            row.local_due = row.next_run.astimezone(ZoneInfo(row.zone)).strftime("%m-%d %H:%M")
    return page(request, "plans", "定时计划", plans=rows, now=timezone.now())


@operator
@require_http_methods(["GET", "POST"])
@transaction.atomic
def edit_plan(request, pk=None):
    plan = (
        get_object_or_404(own_plans(request).select_for_update(), pk=pk)
        if pk
        else SyncPlan(owner=request.operator)
    )
    if pk and plan.jobs.filter(status__in=planning.LIVE).exists():
        messages.error(request, "请先等待任务结束，或取消当前执行再修改计划。")
        return redirect("plans")
    form = PlanForm(request.POST if request.method == "POST" else None, instance=plan)
    if request.method == "POST" and form.is_valid():
        plan = form.save(commit=False)
        if set(form.changed_data) & {"mode", "query", "keywords", "language", "min_stars", "days"}:
            plan.through = None
            plan.cursor = {}
        plan.next_run = planning.due_after(plan, timezone.now()) if plan.enabled else None
        plan.save()
        messages.success(
            request,
            "计划已保存。" + ("已安排下次运行。" if plan.enabled else "当前已暂停，可先执行一次。"),
        )
        return redirect("plans")
    return page(request, "edit_plan", "编辑计划" if pk else "新建计划", "plans", form=form)


@operator
@require_POST
@transaction.atomic
def plan_action(request, pk):
    plan = get_object_or_404(own_plans(request).select_for_update(), pk=pk)
    action = request.POST.get("action")
    if action == "run":
        if planning.enqueue(plan.pk):
            messages.success(request, "已提交本次执行，不影响定时安排。")
            return redirect("jobs")
        messages.info(request, "当前计划已在队列中或负责人已停用。")
    elif action in ("enable", "pause"):
        plan.enabled = action == "enable"
        plan.next_run = planning.due_after(plan, timezone.now()) if plan.enabled else None
        plan.save(update_fields=["enabled", "next_run"])
        messages.success(request, "已启用。" if plan.enabled else "已暂停定时触发，不影响已提交的任务。")
    elif action == "cancel":
        plan.jobs.filter(status__in=planning.LIVE).update(
            status="cancelled",
            finished_at=timezone.now(),
            result="已取消，本次已写入的项目保留。",
            progress={},
        )
        messages.success(request, "已取消本次任务，定时设置不变。")
    elif action == "reset" and not plan.jobs.filter(status__in=planning.LIVE).exists():
        plan.through = None
        plan.cursor = {}
        plan.save(update_fields=["through", "cursor"])
        messages.success(request, "下轮将按完整活跃窗口重新查找，已有项目仍会去重。")
    return redirect("plans")


@operator
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters("token")
def workspace(request):
    config = Workspace.current()
    access = quota.access_for("GITHUB_PUBLIC_TOKEN")
    worker, _ = GitHubAccess.objects.get_or_create(role="worker")
    if request.method == "POST":
        if not administrator(request):
            raise PermissionDenied
        action = request.POST.get("action")
        if action == "policy":
            try:
                reserve = int(request.POST.get("reserve", ""))
                pool_limit = int(request.POST.get("pool_limit", ""))
                if not 0 <= reserve <= 80 or not 1 <= pool_limit <= 100000:
                    raise ValueError
            except ValueError:
                messages.error(request, "请设置 0–80% 的预留和 1–100000 的项目池上限。")
            else:
                Workspace.objects.filter(pk=1).update(
                    reserve=reserve, pool_limit=pool_limit, translate="translate" in request.POST
                )
                messages.success(request, "用量和翻译设置已更新。")
        elif action in ("test", "set", "clear"):
            role = request.POST.get("role")
            if role not in ("worker", "web"):
                raise PermissionDenied
            row = worker if role == "worker" else access
            token = request.POST.get("token", "").strip()
            if action != "test":
                if settings.DEMO_MODE or not (
                    request.is_secure() or request.get_host().split(":")[0] in ("localhost", "127.0.0.1")
                ):
                    messages.error(request, "仅允许在正式工作区通过 HTTPS 或本机配置令牌。")
                    return redirect("settings")
                if action == "set" and not (
                    16 <= len(token) <= 512
                    and token.isascii()
                    and token.isprintable()
                    and " " not in token
                ):
                    messages.error(request, "请输入有效的只读令牌。")
                    return redirect("settings")
                row.encrypted = seal(token) if action == "set" else ""
                row.result = ""
                row.checked_at = None
                row.save(update_fields=["encrypted", "checked_at", "result"])
                messages.success(request, "凭据已更新，请测试连接。")
            elif role == "web":
                with Explorer() as client:
                    messages.info(request, quota.probe(client, "web"))
            else:
                GitHubAccess.objects.filter(pk="worker").update(probe=True)
                messages.info(request, "已请求后台检查，约 15 秒后刷新查看。")
        elif action == "delivery":
            Workspace.objects.filter(pk=1).update(
                pause_delivery="pause_delivery" in request.POST,
                confirmations="confirmations" in request.POST,
            )
            messages.success(request, "消息策略已更新。")
        return redirect("settings")
    now = timezone.now()
    windows = {item.bucket: item for item in ApiWindow.objects.all()}
    accounts = []
    for row in [worker, access]:
        auth = bool(row.encrypted or row.environment_set)
        known = bool(row.encrypted or row.environment_set is not None)
        stats = []
        for resource in ("core", "search"):
            w = windows.get(quota.key(auth, resource)) if known else None
            stats.append((resource.capitalize(), w, bool(w and w.resets_at and w.resets_at > now)))
        accounts.append((row, stats))
    return page(
        request,
        "settings",
        "系统设置",
        accounts=accounts,
        now=now,
        admin=administrator(request),
        config=config,
        pool=Project.objects.filter(active=True, sample=False).count(),
        online=bool(config.heartbeat and config.heartbeat > now - timedelta(minutes=2)),
    )


@operator
@require_http_methods(["GET", "POST"])
def rules(request):
    config = Workspace.current()
    if request.method == "POST":
        if not administrator(request):
            raise PermissionDenied
        action = request.POST.get("action")
        if action in ("enable", "disable"):
            config.auto_review = action == "enable"
            config.save(update_fields=["auto_review"])
            messages.success(
                request, "已启用新来源自动核验。" if config.auto_review else "已停止自动核验。"
            )
        elif action in ("apply", "undo"):
            count = evidence.apply_rule(action == "undo")
            messages.success(request, f"已处理 {count} 条入口。")
        return redirect("rules")
    candidates = evidence.preview()
    return page(
        request,
        "rules",
        "审核规则",
        admin=administrator(request),
        config=config,
        matched=candidates.count(),
        examples=candidates.select_related("project")[:6],
        logs=ReviewLog.objects.select_related("link__project", "reviewer").order_by("-pk")[:25],
    )
