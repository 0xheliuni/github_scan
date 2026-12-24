"""Owner-scoped templates: substitute a fixed set of plain-text fields, never evaluate code."""

import re
from urllib.parse import urlsplit

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email

from signups.models import CONTACT_CHANNELS, MANUAL_CHANNELS, MessageTemplate

VARIABLES = {
    "project": "项目名称",
    "campaign": "活动名称",
    "purpose": "活动说明",
    "signup_url": "报名链接",
}
PLACEHOLDER = re.compile(r"{{\s*(project|campaign|purpose|signup_url)\s*}}")
EXAMPLES = {
    "个人邀请": "Hi! Thanks for signing up for {{campaign}} and contributing to {{project}}. "
    "Would you be open to a conversation this week? If so, what time works for you? "
    "You can reply or withdraw here: {{signup_url}}",
    "社区招募": "We're inviting contributors to {{project}} to join {{campaign}}. "
    "{{purpose}}\n\nInterested? See the details and choose how to be contacted: {{signup_url}}",
}


def check_placeholders(text):
    rest = PLACEHOLDER.sub("", text)
    if "{{" in rest or "}}" in rest:
        raise ValidationError("存在未知或未闭合的变量，请使用下方提供的变量。")


class TemplateForm(forms.Form):
    name = forms.CharField(max_length=64)
    channel = forms.ChoiceField(choices=[("", "全部渠道"), *CONTACT_CHANNELS.items()], required=False)
    body = forms.CharField(
        max_length=2000, validators=[check_placeholders], widget=forms.Textarea(attrs={"rows": 6})
    )


class ManualAccountForm(forms.Form):
    channel = forms.ChoiceField(choices=MANUAL_CHANNELS)
    name = forms.CharField(max_length=64)
    identity = forms.CharField(max_length=250)

    def clean_identity(self):
        value = self.cleaned_data["identity"]
        if self.cleaned_data.get("channel") == "email":
            validate_email(value)
            return value.lower()
        if value.startswith("https://"):
            URLValidator(schemes=["https"])(value)
            parts = urlsplit(value)
            if not (
                parts.username
                or parts.password
                or parts.query
                or parts.fragment
                or "\\" in value
                or "@" in parts.netloc
            ):
                return value.rstrip("/")
        elif re.fullmatch(r"[\w@.+-]{1,100}", value):
            return value
        raise ValidationError("请使用自己的公开用户名或不含参数的 HTTPS 主页。")


def templates_for(owner, channel):
    return MessageTemplate.objects.filter(owner=owner, channel__in=("", channel)).order_by("name", "pk")


def template_options(request, channel, project, campaign):
    values = {
        "project": project.full_name,
        "campaign": campaign.title,
        "purpose": campaign.purpose,
        "signup_url": request.build_absolute_uri(campaign.get_absolute_url()),
    }
    options = templates_for(request.operator, channel)
    for row in options:
        row.preview = PLACEHOLDER.sub(lambda match: values[match[1]], row.text)
    return options


def selected_template(request, channel):
    key = request.POST.get("template", "")
    if not key:
        return None
    if re.fullmatch(r"[1-9][0-9]{0,17}", key):
        row = templates_for(request.operator, channel).filter(pk=key).first()
        if row:
            return row
    raise ValidationError("所选模板已删除或不适用于此渠道，请重新选择。")
