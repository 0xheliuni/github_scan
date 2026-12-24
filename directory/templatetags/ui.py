from django import template
from django.utils.html import format_html

from directory.translation import chinese

register = template.Library()
ICONS = {
    "connect": "M2 21v-2a5 5 0 0 1 5-5h5a5 5 0 0 1 5 5v2M5.5 7a4 4 0 1 0 8 0 4 4 0 0 0-8 0M19 7v6m-3-3h6",
    "id": "M2 4h20v16H2zM5 16c0-3 7-3 7 0M6.5 10a2 2 0 1 0 4 0 2 2 0 0 0-4 0M15 10h4m-4 4h3",
    "history": "M3 10a9 9 0 1 1 2 8M3 5v5h5M12 7v5l3 2",
    "mail": "M3 5h18v14H3zM3 6l9 7 9-7",
    "settings": "M3 7h4m4 0h10M3 17h10m4 0h4M9 5a2 2 0 1 1 0 4 2 2 0 0 1 0-4M15 15a2 2 0 1 1 0 4 2 2 0 0 1 0-4",
    "discover": "M12 2a10 10 0 1 0 0 20 10 10 0 1 0 0-20 M16.8 7.2l-3.1 6.5-6.5 3.1 3.1-6.5z",
    "book": "M5 4q0-2 2-2h10q2 0 2 2v18l-7-5-7 5z",
    "link": "M10 13.8a4 4 0 0 0 5.8 0l4-4a4.2 4.2 0 0 0-6-6l-2 2M14 10.2a4 4 0 0 0-5.8 0l-4 4a4.2 4.2 0 0 0 6 6l2-2",
    "users": "M15 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M8.5 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8 M16 3a4 4 0 0 1 0 8m2 4q4 1 4 6",
    "sync": "M3 11a9 9 0 0 1 15.5-5L21 9m0-6v6h-6 M21 13a9 9 0 0 1-15.5 5L3 15m0 6v-6h6",
    "plus": "M5 12h14M12 5v14",
    "x": "M6 6l12 12m0-12L6 18",
    "chev": "M9 6l6 6-6 6",
    "back": "M15 6l-6 6 6 6",
    "external": "M14 3h7v7m0-7L10 14M9 5H5q-2 0-2 2v12q0 2 2 2h12q2 0 2-2v-4",
    "search": "M10 3a7 7 0 1 0 0 14 7 7 0 1 0 0-14 M16 16l5 5",
    "repo": "M4 19V5q0-2 2-2h13v14H6a2 2 0 0 0 0 4h13v-4 M8 7h7",
    "check": "M4 12l5 5L20 6",
    "clock": "M12 2a10 10 0 1 1 0 20 10 10 0 1 1 0-20 M12 7v5l3 2",
    "download": "M3 15v4q0 2 2 2h14q2 0 2-2v-4M12 3v12m-5-5 5 5 5-5",
    "filter": "M3 6h4m4 0h10M3 18h10m4 0h4M9 4a2 2 0 1 0 0 4 2 2 0 0 0 0-4m6 12a2 2 0 1 0 0 4 2 2 0 0 0 0-4",
    "star": "M12 2l3 6.6 7 .9-5.2 5 1.4 7.2-6.2-3.5-6.2 3.5 1.4-7.2L2 9.5l7-.9z",
    "rise": "M3 18l6-6 4 4 8-10m-6 0h6v6",
    "menu": "M3 6h18M3 12h18M3 18h18",
    "logout": "M10 3H5q-2 0-2 2v14q0 2 2 2h5M9 12h13m-5-5 5 5-5 5",
    "folder": "M3 19V5q0-2 2-2h5l3 3h6q2 0 2 2v11q0 2-2 2H5q-2 0-2-2Z",
    "box": "M2 8l10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5",
    "arrow": "M5 12h14m-6-6 6 6-6 6",
    "copy": "M9 9h12v12H9zM15 6V3H3v12h3",
    "info": "M12 2a10 10 0 1 1 0 20 10 10 0 1 1 0-20M12 11v5m0-9v.5",
}


@register.simple_tag
def icon(name):
    return format_html(
        '<svg class="i i-{}" viewBox="0 0 24 24" aria-hidden="true"><path d="{}"/></svg>',
        name,
        ICONS[name],
    )


@register.filter
def num(value):
    return f"{value:,}"


@register.simple_tag(takes_context=True)
def translation(context, value, private=False):
    if not context.get("show_translation", True):
        return ""
    result = chinese(value, private=private)
    if not result:
        return ""
    return format_html(
        '<small class="translation" lang="zh-Hans" dir="ltr" title="参考译文，请以原文为准">译文：{}</small>',
        result,
    )


@register.filter
def repo_label(value):
    return value.split("/")[-1][:2].upper()


@register.filter
def lang_color(value):
    return {
        "TypeScript": "#3178c6",
        "Python": "#f1b44a",
        "JavaScript": "#e9c74a",
        "Go": "#00aec1",
        "Rust": "#b4582e",
        "Java": "#dd6d27",
        "C++": "#e77a9e",
    }.get(value, "#8380bf")


@register.filter
def color(value):
    return sum(map(ord, value)) % 7
