from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.middleware.csrf import rotate_token
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone, translation
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods

from directory.models import Workspace

from . import github
from .delivery import cancel_pending
from .forms import SignupForm
from .models import Campaign, Invitation, Member, Registration
from .services import confirm_code, issue_code, register, seal, social_reference, unseal


def _signin(request, github_id, token=""):
    member, _ = Member.objects.get_or_create(github_id=github_id)
    request.session.cycle_key()
    rotate_token(request)
    request.session["signup_member"] = member.pk
    request.session["signup_token"] = seal(token)


def _signout(request):
    for key in ("signup_member", "signup_token", "join_oauth"):
        request.session.pop(key, None)
    request.session.cycle_key()
    rotate_token(request)


def _oauth_enabled():
    return bool(not settings.DEMO_MODE and settings.GITHUB_CLIENT_ID and settings.GITHUB_CLIENT_SECRET)


@never_cache
@require_GET
def callback(request):
    if not _oauth_enabled():
        raise PermissionDenied
    try:
        slug, github_id, token = github.finish(request)
    except ValidationError as exc:
        return HttpResponseBadRequest(exc.messages[0])
    _signin(request, github_id, token)
    return redirect("signups:join", slug=slug)


@transaction.atomic
def _account_action(request, member, campaign, action):
    member = Member.objects.select_for_update().get(pk=member.pk)
    if action == "delete":
        member.delete()
        _signout(request)
        messages.success(request, "Your signup account and responses were deleted.")
        return
    if action == "stop":
        member.do_not_contact = True
        member.save(update_fields=["do_not_contact"])
        cancel_pending(member.registrations.all())
        member.registrations.filter(revoked_at=None).update(
            revoked_at=timezone.now(), encrypted_value="", encrypted_chat=""
        )
        return
    reg = get_object_or_404(Registration.objects.select_for_update(), member=member, campaign=campaign)
    if action == "withdraw":
        cancel_pending(member.registrations.filter(pk=reg.pk))
        reg.revoked_at, reg.encrypted_value, reg.encrypted_chat = timezone.now(), "", ""
        reg.save(update_fields=["revoked_at", "encrypted_value", "encrypted_chat"])
    elif (
        action in ("send_code", "confirm_code")
        and reg.channel == "email"
        and not reg.confirmed_at
        and not reg.revoked_at
        and not member.do_not_contact
        and reg.expires_at > timezone.now()
        and campaign.is_open
    ):
        if action == "send_code":
            code = issue_code(reg)
            messages.success(
                request, f"Demo code: {code}" if code else "Check your email for your code."
            )
        else:
            confirm_code(reg, request.POST.get("code", ""))
            messages.success(request, "Your email has been confirmed.")
    elif action == "reply" and reg.eligible:
        text = request.POST.get("reply", "").strip()
        if not 1 <= len(text) <= 2000:
            raise ValidationError("Please write a reply of up to 2,000 characters.")
        updated = Invitation.objects.filter(registration=reg, replied_at=None).update(
            reply=text, replied_at=timezone.now()
        )
        if not updated:
            raise ValidationError("This invitation has already been answered.")
    else:
        raise PermissionDenied


@never_cache
@sensitive_post_parameters("contact", "code", "reply")
@require_http_methods(["GET", "POST"])
@translation.override("en")
def join(request, slug):
    if settings.DEMO_MODE and request.META.get("REMOTE_ADDR") not in ("127.0.0.1", "::1"):
        raise PermissionDenied
    campaign = get_object_or_404(Campaign.objects.select_related("owner"), slug=slug)
    member = Member.objects.filter(pk=request.session.get("signup_member")).first()
    reg = member and member.registrations.filter(campaign=campaign).select_related("project").first()
    action = request.POST.get("action")
    if action == "login" and _oauth_enabled():
        return redirect(github.start(request, campaign))
    if action == "demo" and settings.DEMO_MODE:
        _signin(request, -1)
        return redirect(campaign)
    if action == "logout":
        _signout(request)
        return redirect(campaign)
    if request.method == "POST" and not member:
        raise PermissionDenied

    form = None
    confirmations = Workspace.current().confirmations
    preview = None
    can_edit = (
        member
        and campaign.is_open
        and not member.do_not_contact
        and not (reg and hasattr(reg, "invitation"))
    )
    editing = request.GET.get("edit") == "1" or action in ("preview", "register")
    try:
        if action and action not in ("register", "preview"):
            _account_action(request, member, campaign, action)
            return redirect(campaign)
        if can_edit and (editing or not reg):
            form = SignupForm(campaign, request.POST if action == "register" else None)
            if action == "preview":
                for name in (
                    "project",
                    "proof_url",
                    "region",
                    "language",
                    "channel",
                    "contact",
                    "time_zone",
                ):
                    if name in request.POST:
                        form.initial[name] = request.POST[name]
                if form.initial.get("channel") in (None, "inbox", "email"):
                    form.initial["channel"] = "other"
                if settings.DEMO_MODE:
                    preview = ["https://www.linkedin.com/in/demo-example", "https://example.org/demo"]
                else:
                    preview = github.my_socials(unseal(request.session.get("signup_token", ""), ttl=900))
            if action == "register" and form.is_valid():
                values = form.cleaned_data
                if not confirmations:
                    values["request_receipt"] = False
                github.verify_pr(values["project"], member.github_id, values["proof_url"])
                register(member, campaign, values)
                request.session.pop("signup_token", None)
                return redirect(campaign)
        elif action:
            raise PermissionDenied
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    reference = None
    if reg and reg.is_social and not reg.confirmed_at and not form:
        reference = social_reference(member, reg.pk)
    return render(
        request,
        "signups/join.html",
        {
            "campaign": campaign,
            "demo": settings.DEMO_MODE,
            "oauth": _oauth_enabled(),
            "member": member,
            "registration": reg,
            "form": form,
            "can_edit": can_edit,
            "preview": preview,
            "reference": reference,
            "confirmations": confirmations,
            "receipt": reg
            and reg.deliveries.filter(
                state="sent", purpose="receipt", consent_at=reg.consent_at
            ).first(),
            "now": timezone.now(),
        },
    )
