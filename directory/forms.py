import re
from datetime import timedelta
from urllib.parse import urlsplit

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.utils import timezone

from .models import KINDS, PLATFORMS, Project, SyncJob
from .sync import REPO, TOPIC


class SyncForm(forms.Form):
    mode = forms.ChoiceField(choices=SyncJob.MODES)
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


class LinkForm(forms.Form):
    platform = forms.ChoiceField(choices=PLATFORMS)
    kind = forms.ChoiceField(choices=KINDS)
    purpose = forms.CharField(max_length=160)
    url = forms.CharField(max_length=500)
    source_url = forms.CharField(max_length=500)
    project_channel = forms.BooleanField()

    def clean(self):
        data = super().clean()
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
