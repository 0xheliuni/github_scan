"""Optional end-to-end verification with a local, disposable demo database."""

from pathlib import Path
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
server = create_server(get_wsgi_application(), host="127.0.0.1", port=0)
threading.Thread(target=server.run, daemon=True).start()
url = "http://127.0.0.1:" + str(server.effective_port)
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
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
    b.close()
server.close()
from django.db import connections

connections.close_all()
work.cleanup()
