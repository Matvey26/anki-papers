import sqlite3

import pytest
from support_browser import live_browser
from support_webapp import csrf, identify, make_app, pdf_bytes, screenshot_bytes

expect = pytest.importorskip("playwright.sync_api").expect


def test_sitewide_feedback_with_picker_paste_and_retry(tmp_path):
    app = make_app(tmp_path, SESSION_COOKIE_SECURE=False)
    client = app.test_client()
    token = csrf(identify(client))
    client.post("/upload/pdf", data={"csrf_token": token, "file": (pdf_bytes(), "reader.pdf")})
    with live_browser(app) as (browser, origin):
        context = browser.new_context(viewport={"width": 375, "height": 720})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        launcher = page.get_by_role("button", name="Обратная связь")
        dialog = page.get_by_role("dialog", name="Обратная связь")
        page.goto(origin + "/login")
        launcher.click()
        dialog.get_by_role("button", name="Отправить").click()
        expect(dialog.get_by_role("alert")).to_have_text("Добавьте описание или скриншот.")
        page.keyboard.press("Escape")
        context.add_cookies([{"name": "session", "value": client.get_cookie("session").value, "url": origin}])
        for path in ["/settings", "/dashboard"]:
            page.goto(origin + path)
            expect(launcher).to_be_visible()
        page.locator(".article-open").click()
        page.locator(".pdf-page.ready").wait_for()
        launcher.click()
        box = dialog.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 375
        dialog.get_by_text("Предложение", exact=True).click()
        dialog.get_by_label("Описание").fill("Показывать страницу в закладке")
        picked = screenshot_bytes("JPEG")
        pasted = screenshot_bytes()
        picker = dialog.locator("input[type=file]")
        picker.set_input_files([
            {"name": "remove.jpg", "mimeType": "image/jpeg", "buffer": picked},
            {"name": "экран.jpg", "mimeType": "image/jpeg", "buffer": picked},
        ])
        dialog.get_by_role("button", name="Убрать remove.jpg").click()
        dialog.get_by_label("Описание").evaluate("""(node, bytes) => {
          const data = new DataTransfer();
          data.items.add(new File([new Uint8Array(bytes)], "буфер.png", {type: "image/png"}));
          node.dispatchEvent(new ClipboardEvent("paste", {bubbles: true, clipboardData: data}));
        }""", list(pasted))
        expect(dialog.locator("#feedback-previews li")).to_have_count(2)

        def lose_receipt(route):
            assert route.fetch().status == 201
            route.abort()

        page.route("**/api/feedback", lose_receipt, times=1)
        submit = dialog.get_by_role("button", name="Отправить")
        submit.click()
        expect(dialog.get_by_role("alert")).to_contain_text("Соединение прервалось")
        expect(dialog.get_by_label("Описание")).to_have_value("Показывать страницу в закладке")
        expect(dialog.locator("#feedback-previews li")).to_have_count(2)
        with page.expect_response(lambda r: r.url.endswith("/api/feedback")) as retry:
            submit.click()
        assert retry.value.status == 200
        expect(dialog).to_be_hidden()
        expect(page.locator("#feedback-sent")).to_have_text("Сообщение отправлено")
        launcher.click()
        expect(dialog.get_by_label("Описание")).to_have_value("")
        expect(dialog.locator("#feedback-previews li")).to_have_count(0)
        assert not errors
        with sqlite3.connect(app.config["DATABASE"]) as db:
            assert db.execute("SELECT kind, page FROM feedback_reports").fetchall() == [
                ("idea", page.url.removeprefix(origin)),
            ]
            assert db.execute("SELECT content FROM feedback_screenshots ORDER BY position").fetchall() == [
                (picked,), (pasted,),
            ]
