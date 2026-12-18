import re
from datetime import timedelta
from urllib.parse import urlsplit

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator, validate_email
from django.utils import timezone

from .models import KINDS, PLATFORMS, Project, SyncJob, SyncPlan
from .sync import REPO, TOPIC


class SyncForm(forms.Form):
    mode = forms.ChoiceField(choices=[(k, v) for k, v in SyncJob.MODES.items() if k != "sources"])
    query = forms.CharField(max_length=220, required=False)
    limit = forms.IntegerField(min_value=1, max_value=100, required=False)
    min_stars = forms.IntegerField(min_value=0, max_value=10000000, required=False)

    def clean(self):
        data = super().clean()
        mode = data.get("mode")
        query = data.get("query", "").strip().lower()
        if mode == "repo":
            query = query.removeprefix("https://github.com/").rstrip("/")
            if not REPO.fullmatch(query):
                raise ValidationError("请输入公开仓库全名，例如 django/django。")
        elif mode == "topic" and not TOPIC.fullmatch(query):
            raise ValidationError("主题限 1–50 个小写英文字母、数字或连字符。")
        data["query"] = "" if mode == "refresh" else query
        if data.get("limit") is None:
            data["limit"] = 10
        if data.get("min_stars") is None:
            data["min_stars"] = 1000
        return data


class PlanForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.is_bound:
            self.data = self.data.copy()
            hidden = ["interval"] if self.data.get("cadence") == "daily" else ["at"]
            if self.data.get("mode") != "topic":
                hidden += ["query", "keywords", "language", "min_stars", "days", "daily_limit"]
            for key in hidden:
                self.data[key] = self.initial.get(key, getattr(self.instance, key))

    min_stars = forms.IntegerField(min_value=0, max_value=100000000, initial=1000)
    days = forms.IntegerField(min_value=1, max_value=3650, initial=90)
    limit = forms.IntegerField(min_value=1, max_value=1000, initial=100)
    daily_limit = forms.IntegerField(min_value=1, max_value=1000, initial=20)
    interval = forms.IntegerField(min_value=15, max_value=10080, initial=360)
    at = forms.TimeField(widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}), initial="09:00")

    class Meta:
        model = SyncPlan
        fields = (
            "name",
            "mode",
            "query",
            "keywords",
            "language",
            "min_stars",
            "days",
            "limit",
            "daily_limit",
            "readmes",
            "cadence",
            "at",
            "interval",
            "zone",
            "enabled",
        )

    def clean_zone(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        zone = self.cleaned_data["zone"]
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValidationError("请输入有效时区，如 Asia/Shanghai。") from None
        return zone

    def clean(self):
        data = super().clean()
        if data.get("mode") != "topic":
            data.update(query="", keywords="", language="", readmes=data.get("mode") == "sources")
        else:
            topic = data.get("query", "").lower()
            if not topic and not data.get("keywords"):
                self.add_error("query", "请至少填写主题或关键词。")
            elif topic and not TOPIC.fullmatch(topic):
                self.add_error("query", "请输入单一 GitHub 主题，例如 developer-tools。")
            else:
                data["query"] = topic
            for field in ("keywords", "language"):
                if not re.fullmatch(r"[\w .+#-]*", data.get(field, "")):
                    self.add_error(field, "仅限文字、数字、空格和 . + # -。")
        return data


class LinkForm(forms.Form):
    platform = forms.ChoiceField(choices=PLATFORMS)
    kind = forms.ChoiceField(choices=KINDS)
    purpose = forms.CharField(max_length=160)
    url = forms.CharField(max_length=500)
    source_url = forms.CharField(max_length=500)
    project_channel = forms.BooleanField()

    def clean(self):
        data = super().clean()
        if data.get("platform") == "team_email":
            address = data.get("url", "").lower()
            validate_email(address)
            role, domain = address.rsplit("@", 1)
            URLValidator(schemes=["https"])(data.get("source_url", ""))
            host = (urlsplit(data.get("source_url", "")).hostname or "").lower().removeprefix("www.")
            if role not in {
                "partnerships",
                "partnership",
                "community",
                "collaboration",
                "collaborations",
                "partners",
                "business",
                "hello",
                "contact",
            } or not (domain == host or host.endswith("." + domain)):
                raise ValidationError("只接受来源官网同域的合作或团队地址，不能保存个人邮箱。")
            data["kind"] = "form"
            data["team_email"] = address
            data["url"] = data.get("source_url", "")
        for key in ("url", "source_url"):
            url = data.get(key, "")
            URLValidator(schemes=["https"])(url)
            page = urlsplit(url)
            if page.username or page.password or "\\" in url or "@" in page.netloc:
                raise ValidationError("请使用不含账号凭据的 HTTPS 页面。")
        if re.search(r"(?:linkedin\.com/in/|discord\.com/users/|mailto:)", data["url"], re.I):
            raise ValidationError("仅收录项目或团队的公共入口。")
        return data


class CampaignForm(forms.Form):
    title = forms.CharField(max_length=180)
    purpose = forms.CharField(max_length=1400)
    projects = forms.ModelMultipleChoiceField(queryset=Project.objects.filter(active=True))
    days = forms.IntegerField(min_value=1, max_value=90)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["projects"].queryset = Project.objects.filter(active=True, sample=settings.DEMO_MODE)

    def clean_days(self):
        return timezone.now() + timedelta(days=self.cleaned_data["days"])
