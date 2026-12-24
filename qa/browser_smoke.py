"""Optional end-to-end verification with a local, disposable demo database."""

from pathlib import Path
from unittest.mock import patch
import os, sys, tempfile, threading
from playwright.sync_api import sync_playwright, expect

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base))
os.environ["DEMO_MODE"] = "1"
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
import django
from django.conf import settings
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from waitress import create_server

work = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
settings.DATABASES["default"]["NAME"] = str(Path(work.name) / "smoke.sqlite3")
django.setup()
call_command("migrate", verbosity=0)
call_command("seed_demo", verbosity=0)
from directory.models import Project

Project.objects.create(
    pk=1,
    full_name="demo/project",
    description="A fast framework for building web applications. It includes a library of tools for developers.",
)
Project.objects.create(
    pk=2, full_name="demo/chinese", description="面向开发者的开源项目和社区发现工具。" * 6
)
server = create_server(get_wsgi_application(), host="127.0.0.1", port=0)
threading.Thread(target=server.run, daemon=True).start()
url = "http://127.0.0.1:" + str(server.effective_port)
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True, executable_path=os.getenv("CHROMIUM_PATH"))
    ctx = b.new_context(base_url=url, viewport={"width": 1440, "height": 990})
    ctx.set_default_timeout(3700)
    a = ctx.new_page()

    def watch(pg):
        pg.on("pageerror", lambda ex: print("browser error", str(ex)))
        pg.on(
            "response",
            lambda r: print("http error", r.url, r.status) if r.status >= 400 else None,
        )
        pg.on("dialog", lambda d: d.accept())

    watch(a)
    summary = a.locator(".repo-summary")
    preview = a.locator(".repo-preview")
    for name in ("chinese", "project"):
        a.goto("/?q=demo%2F" + name)
        lines = summary.locator("small").all_text_contents()
        assert len(lines) == (1 if name == "chinese" else 2)
        line_height = summary.locator("small").first.evaluate("el => parseFloat(getComputedStyle(el).lineHeight)")
        assert abs(summary.bounding_box()["height"] - 2 * line_height) < 1
        row = a.locator("tbody tr").bounding_box()
        expect(preview).to_be_hidden()
        summary.hover()
        expect(preview.locator("small")).to_have_text(lines)
        assert a.locator("tbody tr").bounding_box() == row
        a.mouse.move(0, 0)
        expect(preview).to_be_hidden()
    translated = a.locator(".repo .translation")
    expect(translated).to_be_visible()
    assert translated.inner_text().startswith("译文：")
    assert translated.bounding_box()["y"] > a.locator(".repo small").first.bounding_box()["y"]
    a.set_viewport_size({"width": 375, "height": 820})
    assert a.evaluate("document.documentElement.scrollWidth <= innerWidth")
    summary.hover()
    expect(preview).to_be_in_viewport(ratio=1)
    a.keyboard.press("Escape")
    expect(preview).to_be_hidden()
    a.locator(".repo").click()
    expect(a.locator(".intro .translation")).to_be_visible()
    a.set_viewport_size({"width": 1440, "height": 990})
    print("offline translation / catalog / detail / mobile OK")
    a.goto("/")
    a.locator("select[name=language]").select_option("Python")
    a.wait_for_url("**/*language=Python*")
    assert a.locator("tbody tr").count() == 4
    a.locator("button[data-open=more-filters]").click()
    a.locator("#more-filters [name=min_stars]").fill("90000")
    a.locator("#more-filters .primary").click()
    assert a.locator("tbody tr").count() == 1
    with a.expect_download() as down:
        a.locator("[href*=csv]").click()
    assert "fastapi/fastapi" in down.value.path().read_text(encoding="utf-8")
    a.locator(".repo").click()
    assert a.locator('a[href*="/graphs/contributors"]').count() == 1
    a.locator("[data-open=new-link]").click()
    a.locator("[name=url]").fill("https://example.org/opensource")
    a.locator("#new-link [name=purpose]").fill("test forum")
    a.locator("#new-link [name=project_channel]").check()
    a.locator("#new-link .primary").click()
    a.goto("/reviews/")
    a.locator("button[value=approved]").first.click()
    expect(a.locator(".notice")).to_contain_text("已核验")
    a.goto("/sync/")
    a.locator("[data-open=new-sync]").click()
    a.locator("select[name=mode]").select_option("topic")
    a.locator("[name=query]").fill("developer-tools")
    a.locator(".sync-form .primary").click()
    expect(a.locator("[data-busy]")).to_be_visible()
    print("filters / CSV / project detail / review / enqueue OK")
    a.goto("/campaigns/")
    a.locator("[data-open=new-campaign]").click()
    a.locator("[name=title]").fill("Demo developer event")
    a.locator("[name=purpose]").fill("Trial signup")
    a.locator("[name=projects]").first.check()
    a.locator("#new-campaign .primary").click()
    signup = a.locator('a[href^="/join/"]').first.get_attribute("href")
    p = ctx.new_page()
    watch(p)
    p.goto(signup)
    expect(p.locator(".translation")).to_have_count(0)
    p.locator("[value=demo]").click()
    p.locator("[name=region]").fill("CA")
    p.locator("[name=proof_consent]").check()
    p.locator("[name=contact_consent]").check()
    p.locator("button[value=register]").click()
    expect(p.locator("body")).to_contain_text("Registration confirmed")
    a.reload()
    a.locator("[data-open^=send-]").first.click()
    a.locator("dialog[open] [name=message]").fill("Demo invitation")
    a.locator("dialog[open] .primary").click()
    p.reload()
    expect(p.locator("body")).to_contain_text("Demo invitation")
    p.locator("[name=reply]").fill("Demo reply")
    p.locator("[value=reply]").click()
    a.reload()
    expect(a.locator("body")).to_contain_text("Demo reply")
    p.locator("[value=withdraw]").click()
    a.reload()
    assert "Demo reply" not in a.locator("body").inner_text()
    print("campaign / sign up / invitation / reply / withdrawal OK")
    p.goto("/join/devtools/")
    p.locator("[name=channel]").select_option("instagram")
    p.locator("[name=contact]").fill("demo_sender")
    for box in ["share", "proof_consent", "contact_consent"]:
        p.locator("[name=" + box + "]").check()
    p.locator("[value=register]").click()
    ref = p.locator(".reference").inner_text()
    a.goto("/campaigns/1/")
    assert "demo_sender" not in a.content()
    a.locator("[name=observed]").fill("demo_sender")
    a.locator("[name=reference]").fill(ref)
    a.locator("form[action*=confirm] button").click()
    assert "demo_sender" not in a.content()
    a.locator("button[value=yes]").click()
    expect(a.locator("#private-contact")).to_have_text("demo_sender")
    a.goto("/campaigns/1/")
    assert "demo_sender" not in a.content()
    assert a.locator("button[value=yes]").count() == 0
    p.reload()
    p.locator("details summary").click()
    p.locator("[value=delete]").click()
    print("social verification / one-time access / deletion OK")
    # Exercise the real templates and Markdown extraction, never GitHub itself.
    from directory.test_sync import readme, reply, repo

    person = {"login": "sample-dev", "type": "User", "id": 7, "contributions": 36}
    with patch.dict(os.environ, {"GITHUB_PUBLIC_TOKEN": ""}), patch("requests.Session.get") as get:
        second = {**person, "id": 8, "login": "second"}
        pr = {
            "user": person,
            "pull_request": {"merged_at": "2026-01-01"},
            "number": 8,
            "repository_url": "https://api.github.com/repos/sample-org/library",
            "body": "Follow me on https://bsky.app/profile/demo.test",
            "title": "Improve docs",
        }
        responses = {
            "/repos/demo/project": reply(repo()),
            "/repos/demo/project/contributors": reply([person, second]),
            "/users/sample-dev": reply(
                {
                    **person,
                    "bio": "Open source developer",
                    "blog": "https://example.org",
                    "public_repos": 1,
                }
            ),
            "/users/sample-dev/social_accounts": reply([{"url": "https://linkedin.com/in/demo"}]),
            "/repos/sample-dev/sample-dev/readme": readme(
                "No DMs.\n\n[Contact me](https://example.org/contact)"
            ),
            "/users/second": reply(second),
            "/users/second/social_accounts": reply([]),
            "/repos/second/second/readme": reply(status=404),
            "/users/sample-dev/repos": reply(
                [repo(3, "sample-dev/tools", owner=person, description="Learning tools")]
            ),
            "/repos/sample-dev/tools/readme": readme(
                "[Discuss](https://discord.gg/demo)\nFollow me on [X](https://x.com/sample_dev)"
            ),
            "/search/issues": reply({"items": [pr]}),
            "/repos/sample-org/library": reply(repo(4, "sample-org/library")),
            "/repos/sample-org/library/readme": readme(
                "@sample-dev [Telegram](https://t.me/sample_dev)\n@another https://x.com/other"
            ),
        }
        get.side_effect = lambda url, **kwargs: responses[url.removeprefix("https://api.github.com")]
        a.goto("/projects/1/")
        a.get_by_text("查看贡献者", exact=True).click()
        expect(a.locator(".person")).to_have_count(2)
        assert get.call_count == 2
        a.locator("[data-contact-filter]").select_option("none")
        expect(a.locator(".person:visible")).to_have_count(1)
        expect(a.locator(".person:visible")).to_contain_text("@second")
        expect(a.locator("[data-check-people]")).to_contain_text("检查完成")
        a.locator("[data-contact-filter]").select_option("found")
        a.locator("[data-find-person]").fill("@SAMPLE")
        expect(a.locator(".person:visible")).to_have_count(1)
        if os.getenv("ATLAS_QA_CAPTURES"):
            a.screenshot(
                path=str(Path(os.environ["ATLAS_QA_CAPTURES"]) / "people-1440.png"),
                full_page=True,
                animations="disabled",
            )
        a.locator(".person:visible").click()
        expect(a.locator(".channel")).to_have_count(3)
        expect(a.locator(".profile-panel .translation")).to_contain_text("译文：")
        expect(a.locator(".preferences")).to_contain_text("译文：请勿私信。")
        expect(a.locator(".work-item .translation")).to_contain_text("译文：")
        expect(a.locator("[data-check-projects]")).to_contain_text("本页已查完")
        expect(a.locator(".sourced-link")).to_have_count(3)
        for item in ["sample-dev/tools · README", "sample-org/library · PR #8", "t.me/sample_dev"]:
            expect(a.locator("[data-results]")).to_contain_text(item)
        assert "x.com/other" not in a.content()
        a.get_by_text("查看交流入口", exact=True).click()
        expect(a.locator(".work-links")).to_contain_text("Discord")
        expect(a.locator("[data-check-projects]")).to_contain_text("本页已查完")
        for width in (1440, 375):
            a.set_viewport_size({"width": width, "height": 820})
            assert a.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if os.getenv("ATLAS_QA_CAPTURES"):
                a.screenshot(
                    path=str(Path(os.environ["ATLAS_QA_CAPTURES"]) / f"contributor-{width}.png"),
                    full_page=True,
                    animations="disabled",
                )
        a.get_by_text("参与项目 · 合并 PR", exact=True).click()
        expect(a.locator("#work")).to_contain_text("sample-org/library")
        expect(a.locator("[data-check-projects]")).to_contain_text("本页已查完")
        a.get_by_text("贡献者列表", exact=True).click()
        expect(a.locator("[data-contact-filter]")).to_have_value("found")
        expect(a.locator(".person:visible")).to_have_count(1)
        a.locator("[data-contact-filter]").select_option("")
        assert a.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if os.getenv("ATLAS_QA_CAPTURES"):
            a.screenshot(
                path=str(Path(os.environ["ATLAS_QA_CAPTURES"]) / "people-375.png"),
                full_page=True,
                animations="disabled",
            )
        assert get.call_count == len(responses), get.call_args_list
        print("contact filters / automatic project checks / source attribution / cache / mobile OK")
    a.set_viewport_size({"width": 1440, "height": 980})
    a.goto("/settings/")
    expect(a.locator("h1")).to_have_text("系统设置")
    a.locator("input[name=reserve]").fill("25")
    a.get_by_role("button", name="保存设置").click()
    expect(a.locator("input[name=reserve]")).to_have_value("25")
    a.goto("/sync/plans/new/")
    a.locator("#id_name").fill("示例 · 开发者工具")
    a.locator("#id_query").fill("developer-tools")
    a.locator("#id_cadence").select_option("interval")
    a.locator("#id_interval").fill("360")
    expect(a.locator("[data-estimate]")).to_contain_text("40 Core")
    a.get_by_role("button", name="保存计划").click()
    expect(a.locator(".link-row")).to_contain_text("每 360 分钟")
    a.locator("button[value=enable]").click()
    expect(a.locator("button[value=pause]")).to_be_visible()
    a.locator("button[value=pause]").click()
    a.locator("button[value=run]").click()
    expect(a.locator("[data-busy]")).to_be_visible()
    a.goto("/sync/plans/")
    a.locator("button[value=cancel]").click()
    expect(a.locator("button[value=run]")).to_be_visible()
    print("settings / schedule / start / pause / enqueue / cancel OK")
    a.goto("/messages/templates/")
    a.locator("input[name=name]").fill("英语访谈")
    a.locator("[name=body]").fill("Hello world")
    a.get_by_role("button", name="保存模板").click()
    a.goto("/messages/")
    a.get_by_text("写消息", exact=True).first.click()
    compose_url = a.url
    a.locator("[data-template]").select_option(index=1)
    expect(a.locator("[name=body]")).to_have_value("Hello world")
    a.locator("[name=body]").fill("感谢您参与我们的开源项目。")
    a.locator("[value=translate]").click()
    assert any(c.isascii() and c.isalpha() for c in a.locator("[name=body]").input_value())
    a.locator("[value=save]").click()
    expect(a.locator("section .preferences .translation")).to_be_visible()
    a.locator("[value=queue]").click()
    expect(a.get_by_text("取消发送", exact=True)).to_be_visible()
    a.get_by_text("取消发送", exact=True).click()
    print("template / Chinese to English / draft review / queue / cancel OK")
    a.goto("/messages/accounts/?channel=discussions&add=manual")
    manual = a.locator("#add-manual")
    expect(manual).to_be_visible()
    expect(manual.locator("[name=channel]")).to_have_value("discussions")
    manual.locator("[name=name]").fill("社区联络组")
    manual.locator("[name=identity]").fill("@demo-team")
    manual.locator("button.primary").click()
    expect(a.locator(".link-row")).to_contain_text("社区联络组")
    a.goto("/messages/templates/")
    a.get_by_role("button", name="社区招募").click()
    expect(a.locator("[data-preview]")).to_contain_text("demo/toolkit")
    a.locator("#id_channel").select_option("discussions")
    a.get_by_role("button", name="保存模板").click()
    a.locator(".link-row").filter(has_text="社区招募").get_by_text("编辑").click()
    a.locator("#id_name").fill("社区首帖")
    a.get_by_role("button", name="保存模板").click()
    start_url = "/messages/start/?campaign=1&project=90000000001"
    a.goto(start_url)
    a.get_by_text("准备联系", exact=True).click()
    community_url = a.url
    a.locator("[data-result] [name=account]").select_option(index=1)
    a.locator("[data-template]").select_option(label="社区首帖 · Discussions")
    body = a.locator("[data-copy-body]").input_value()
    assert "vercel/next.js" in body and url + "/join/devtools/" in body and "{{" not in body
    a.locator("[data-copy-text]").click()
    expect(a.locator("[data-copy-status]")).not_to_be_empty()
    expect(a.locator(".contact-timeline .event-row")).to_have_count(0)
    a.locator("[data-result] [name=confirm]").check()
    a.locator("[data-result] [name=note]").fill("模拟人工沟通")
    a.get_by_text("保存联系记录", exact=True).click()
    expect(a.locator(".event-row")).to_contain_text("模拟人工沟通")
    expect(a.locator("[data-manual]")).to_have_count(0)
    a.locator("[data-result] [name=kind]").select_option("external_reply")
    a.get_by_text("保存联系记录", exact=True).click()
    a.get_by_text("全部记录", exact=True).click()
    expect(a.locator(".event-row")).to_have_count(2)
    a.locator("[name=kind]").select_option("manual")
    expect(a.locator(".event-row")).to_have_count(1)
    expect(a.locator(".event-row")).to_contain_text("社区首帖")
    expect(a.locator(".event-row")).not_to_contain_text("@demo-team")
    print("account pool / channel template / manual contact / follow-up / filtered timeline OK")
    for path in [
        "/settings/",
        "/sync/plans/",
        "/sync/plans/new/",
        "/reviews/rules/",
        "/messages/",
        "/messages/accounts/",
        "/messages/templates/",
        "/messages/log/",
        start_url,
        community_url,
        compose_url,
    ]:
        a.goto(path)
        for width in (1440, 375):
            a.set_viewport_size({"width": width, "height": 900})
            assert a.evaluate("document.documentElement.scrollWidth <= innerWidth"), (path, width)
            if os.getenv("ATLAS_QA_CAPTURES") and path in (
                "/settings/",
                "/sync/plans/new/",
                "/messages/",
                "/messages/log/",
                "/messages/templates/",
                "/messages/accounts/",
                start_url,
                community_url,
                compose_url,
            ):
                a.screenshot(
                    path=str(
                        Path(os.environ["ATLAS_QA_CAPTURES"])
                        / (path.removeprefix(url).split("?")[0].strip("/").replace("/", "-") + f"-{width}.png")
                    ),
                    full_page=True,
                    animations="disabled",
                )
    print("new pages desktop and mobile OK")
    b.close()
server.close()
from django.db import connections

connections.close_all()
work.cleanup()
