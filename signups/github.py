"""GitHub identity, the applicant's own social links, and one submitted pull request."""

import base64
import hashlib
import re
import secrets
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone


def callback_url(request):
    return request.build_absolute_uri(reverse("signups:callback"))


def start(request, campaign):
    verifier = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(32)
    request.session["join_oauth"] = {
        "state": state,
        "slug": campaign.slug,
        "verifier": verifier,
        "created": timezone.now().timestamp(),
    }
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return "https://github.com/login/oauth/authorize?" + urlencode(
        {
            "client_id": settings.GITHUB_CLIENT_ID,
            "redirect_uri": callback_url(request),
            "scope": "",
            "state": state,
            "code_challenge_method": "S256",
            "code_challenge": challenge.decode().rstrip("="),
        }
    )


def _get(path, token=None):
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = requests.get(
            "https://api.github.com/" + path, headers=headers, timeout=10, allow_redirects=False
        )
        if response.status_code == 200:
            return response.json()
    except (requests.RequestException, ValueError):
        pass
    raise ValidationError("GitHub could not verify this information. Check it and try again.")


def finish(request):
    pending = request.session.pop("join_oauth", None)
    code = request.GET.get("code")
    if (
        not pending
        or not code
        or timezone.now().timestamp() - pending["created"] > 600
        or not secrets.compare_digest(pending["state"].encode(), request.GET.get("state", "").encode())
    ):
        raise ValidationError("This sign-in expired. Please start again.")
    try:
        response = requests.post(
            "https://github.com/login/oauth/access_token",
            data={
                "client_id": settings.GITHUB_CLIENT_ID,
                "client_secret": settings.GITHUB_CLIENT_SECRET,
                "code": code,
                "code_verifier": pending["verifier"],
                "redirect_uri": callback_url(request),
            },
            headers={"Accept": "application/json"},
            timeout=10,
            allow_redirects=False,
        )
        if response.status_code == 200:
            token = response.json()["access_token"]
            if isinstance(token, str) and token:
                account = _get("user", token)
                if isinstance(account["id"], int) and account["id"] > 0:
                    return pending["slug"], account["id"], token
    except (requests.RequestException, TypeError, ValueError, KeyError):
        pass
    raise ValidationError("GitHub sign-in failed. Please start again.")


def my_socials(token):
    results = _get("user/social_accounts", token)
    if not isinstance(results, list):
        raise ValidationError("GitHub returned an unexpected response.")
    return [
        row["url"]
        for row in results
        if isinstance(row, dict)
        and isinstance(row.get("url"), str)
        and row["url"].startswith("https://")
        and len(row["url"]) <= 500
    ]


def verify_pr(project, github_id, url):
    match = re.fullmatch(
        r"https://github\.com/([a-z0-9-]+/[\w.-]+)/pull/([1-9]\d{0,9})/?",
        url,
        flags=re.IGNORECASE | re.ASCII,
    )
    if not match or match[1].lower() != project.full_name.lower():
        raise ValidationError("Use a pull request URL from the selected project.")
    if settings.DEMO_MODE:
        if github_id != -1 or not project.sample:
            raise ValidationError("Choose a sample project for the demo.")
        return
    if project.sample or github_id < 1:
        raise ValidationError("Use a public project linked to your account.")
    data = _get(f"repos/{match[1]}/pulls/{match[2]}")
    try:
        repo = data["base"]["repo"]
        if (
            data["merged_at"]
            and data["user"]["id"] == github_id
            and repo["id"] == project.pk
            and repo["private"] is False
        ):
            return
    except (KeyError, TypeError):
        pass
    raise ValidationError("Use your own merged pull request from this public repository.")
