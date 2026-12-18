import re
from urllib.parse import urlsplit

from django import forms
from django.conf import settings
from django.core.validators import URLValidator, validate_email

from .models import Registration, Sender


class SignupForm(forms.Form):
    bot = forms.ModelChoiceField(
        queryset=Sender.objects.none(),
        required=False,
        empty_label="No bot · one-time profile sharing only",
    )
    bot_consent = forms.BooleanField(required=False)
    request_receipt = forms.BooleanField(required=False)
    time_zone = forms.CharField(
        required=False,
        max_length=64,
        widget=forms.TextInput(attrs={"placeholder": "e.g. Europe/London"}),
    )
    project = forms.ModelChoiceField(queryset=None)
    proof_url = forms.URLField(
        max_length=500,
        assume_scheme="https",
        widget=forms.URLInput(attrs={"placeholder": "https://github.com/owner/repo/pull/123"}),
    )
    region = forms.RegexField(
        r"^[a-zA-Z]{2}$",
        max_length=2,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "e.g. CA"}),
    )
    language = forms.CharField(max_length=32, initial="English")
    channel = forms.ChoiceField(choices=Registration.CHANNELS, initial="inbox")
    contact = forms.CharField(
        max_length=500,
        required=False,
        widget=forms.TextInput(
            attrs={"placeholder": "Email, username or profile URL", "autocomplete": "off"}
        ),
    )
    proof_consent = forms.BooleanField()
    contact_consent = forms.BooleanField()
    share = forms.BooleanField(required=False)

    def __init__(self, campaign, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["bot"].queryset = Sender.objects.filter(
            owner=campaign.owner, enabled=True, channel__in=["telegram", "discord"]
        )
        projects = campaign.projects.filter(active=True, sample=settings.DEMO_MODE).order_by("full_name")
        self.fields["project"].queryset = projects
        project = projects.first()
        if project:
            self.initial["project"] = project.pk
            if settings.DEMO_MODE:
                self.initial["proof_url"] = f"{project.github}/pull/1"

    def clean(self):
        data = super().clean()
        channel, value = data.get("channel"), data.get("contact", "")
        if zone := data.get("time_zone"):
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

            try:
                ZoneInfo(zone)
            except (ZoneInfoNotFoundError, ValueError):
                self.add_error("time_zone", "Enter a time zone such as Europe/London.")
        if data.get("bot") and (
            data["bot"].channel != channel
            or not data.get("bot_consent")
            or not re.fullmatch(r"@?[\w.]{2,40}", value)
        ):
            self.add_error(
                "bot", "Choose a matching app, enter your username and opt in to receive an invitation."
            )
        if channel not in ("email", "inbox"):
            data["request_receipt"] = False
        if channel == "inbox":
            data["contact"] = ""
        elif channel == "email":
            try:
                validate_email(value)
            except forms.ValidationError as error:
                self.add_error("contact", error)
        elif channel:
            if value.startswith("https://"):
                try:
                    URLValidator(schemes=["https"])(value)
                    parts = urlsplit(value)
                    if parts.username or parts.query or parts.fragment:
                        raise forms.ValidationError("Use a public profile URL without extra parameters.")
                except forms.ValidationError as error:
                    self.add_error("contact", error)
            elif (
                not re.fullmatch(r"[\w@.-][\w@.:-]{0,99}", value)
                or re.fullmatch(r"[\d.-]{7,}", value)
                or (":" in value and channel != "matrix")
            ):
                self.add_error("contact", "Enter an HTTPS profile URL or username, not a phone number.")
            if not data.get("share"):
                self.add_error("share", "Confirm sharing or choose the private inbox.")
        return data
