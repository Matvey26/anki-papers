"""Exercise IndexedDB, service-worker lifetime and the PDF selection flow in Chromium."""
import gzip
import hashlib
import io
import json
import random
import re
import shutil
import threading
from pathlib import Path

import pytest
from articles_to_anki.storage.database import get_database
from flask import request
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from support_webapp import csrf, identify, make_app
from werkzeug.serving import make_server

browser_api = pytest.importorskip("playwright.sync_api")


def publish(directory, translation):
    groups = [{"part_of_speech": "прил.", "translations": [translation]}]
    acute = [{"part_of_speech": "прил.", "senses": [
        {"translations": ["острый", "тонкий"], "gloss": "Intense; sensitive; sharp."},
        {"translations": ["неотложный", "срочный"], "gloss": "Urgent."},
        {"translations": ["острый"], "gloss": "Of an angle less than 90 degrees."},
        {"translations": ["острый"], "gloss": "Of a medical condition of recent or sudden onset."},
    ]}]
    payload = {
        "format": 1, "words": {"prone": 0, "unknowns": 1, "strasse": 0, "acute": 2}, "folds": {"ß": "ss"},
        "articles": [groups, [{"part_of_speech": "сущ.", "translations": ["неизвестные"]}], acute],
        "padding": random.Random(42).randbytes(32_768).hex(),
    }
    body = gzip.compress(json.dumps(payload).encode(), mtime=0)
    digest = hashlib.sha256(body).hexdigest()
    directory.mkdir(exist_ok=True)
    path = directory / f"{digest}.gz"
    path.write_bytes(body)
    (directory / "manifest.json").write_text(json.dumps({
        "format": 1, "revision": digest, "bytes": len(body),
    }))
    return path


def text_pdf():
    writer = PdfWriter()
    page = writer.add_blank_page(450, 300)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })}),
    })
    contents = DecodedStreamObject()
    contents.set_data(b"BT /F1 14 Tf 30 150 Td (prone unknowns missing) Tj 0 -20 Td (She felt acute pain.) Tj ET")
    page.replace_contents(contents)
    stream = io.BytesIO()
    writer.write(stream)
    stream.seek(0)
    return stream


def select_word(reader, word):
    span = reader.locator(".pdf-page.ready .textLayer span").filter(has_text=word).last
    span.evaluate("""(span, word) => {
      const start = span.firstChild.textContent.indexOf(word);
      getSelection().setBaseAndExtent(span.firstChild, start, span.firstChild, start + word.length);
      span.dispatchEvent(new PointerEvent("pointerup", {bubbles: true}));
    }""", word)


def check_saved_acute(reader, app):
    expect = browser_api.expect
    reader.set_viewport_size({"width": 375, "height": 360})
    reader.reload()
    select_word(reader, "acute")
    expect(reader.locator("#selection-translation li")).to_have_count(4)
    with reader.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/highlights")) as saved:
        reader.get_by_role("button", name="Добавить «acute»").click()
    highlight = saved.value.json()["highlight"]
    assert saved.value.ok and highlight["status"] == "pending"
    open_word = reader.get_by_role("button", name="Перевод слова acute")
    open_word.click()
    dictionary = reader.get_by_role("region", name="Словарь").locator(".dictionary-result")
    contextual = reader.get_by_role("region", name="В этом контексте").locator("#highlight-translation")
    expect(contextual).to_have_text("Готовим перевод…")
    expect(dictionary.locator("li")).to_have_count(4)
    first_sense = dictionary.locator("li").first.element_handle()
    scroll = dictionary.evaluate("node => { node.scrollTop = node.scrollHeight; return node.scrollTop }")
    assert scroll > 0

    # Finish the queued translation after the reader has opened and scrolled the local article.
    with app.app_context():
        database = get_database()
        database.execute("UPDATE highlights SET status='ready', replacement=?, translations_json=? WHERE id=?",
                         ("острую", json.dumps(["острый"]), highlight["id"]))
        database.commit()
    expect(contextual).to_have_text("острую", timeout=10000)
    assert first_sense.evaluate("node => node.isConnected")
    assert dictionary.evaluate("node => node.scrollTop") == scroll
    expect(dictionary).to_contain_text("неотложный")

    reader.reload()
    expect(open_word).to_be_visible()
    reader.context.set_offline(True)
    open_word.click()
    expect(contextual).to_have_text("острую")
    expect(dictionary.locator("li")).to_have_count(4)
    expect(dictionary).to_contain_text("срочный")
    reader.context.set_offline(False)


def test_download_update_and_local_reading(tmp_path: Path, monkeypatch):
    directory = tmp_path / "v1"
    initial = publish(directory, "склонный")
    app = make_app(tmp_path, DICTIONARY_PACKAGE_DIR=tmp_path, SESSION_COOKIE_SECURE=False)
    queued = []
    monkeypatch.setattr("articles_to_anki.web.routes.highlights.enqueue_reader_highlight_enrichment",
                        lambda app, **job: queued.append(job))
    resume = threading.Event()
    requests = []

    @app.after_request
    def slow_package(response):
        requests.append(request.full_path)
        if not request.path.endswith(".gz") or response.status_code != 200:
            return response
        response.direct_passthrough = False
        body = response.get_data()

        def chunks():
            yield body[:len(body) // 2]
            resume.wait(15)
            yield body[len(body) // 2:]

        response.response = chunks()
        return response

    client = app.test_client()
    token = csrf(identify(client))
    client.post("/upload/pdf", data={"csrf_token": token, "file": (text_pdf(), "reading.pdf")})
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    expect = browser_api.expect
    try:
        with browser_api.sync_playwright() as playwright:
            chrome = (shutil.which("google-chrome") or shutil.which("chromium")
                      or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
            if not Path(chrome).is_file():
                chrome = playwright.chromium.executable_path
            if not Path(chrome).is_file():
                pytest.skip("Chromium is not installed")
            browser = playwright.chromium.launch(executable_path=chrome)
            context = browser.new_context()
            context.add_cookies([{"name": "session", "value": client.get_cookie("session").value, "url": origin}])
            home, reader, settings = (context.new_page() for _ in range(3))
            home.goto(origin + "/dashboard")
            reader.goto(origin + home.locator(".article-open").get_attribute("href"))
            select_word(reader, "prone")
            expect(reader.locator("#selection-translation")).to_contain_text("нужен словарь")
            settings.goto(origin + "/settings")
            settings.get_by_role("button", name=re.compile("Скачать словарь")).click()
            expect(settings.locator("[data-dictionary-progress] span")).to_have_text(re.compile(r" · [1-9]\d?%"))
            expect(settings.locator("[data-dictionary-install]")).to_be_hidden()
            expect(home.locator("[data-dictionary-progress]")).to_be_visible()
            settings.close()
            resume.set()
            expect(reader.locator("#selection-translation")).to_contain_text("склонный")
            expect(home.locator("[data-dictionary-control]")).to_be_hidden()

            # Neither a cold reader tab nor a word miss requires a lookup request.
            reader.reload()
            reader.locator(".pdf-page.ready").wait_for()
            context.set_offline(True)
            select_word(reader, "unknowns")
            expect(reader.locator("#selection-translation")).to_contain_text("неизвестные")
            select_word(reader, "missing")
            expect(reader.locator("#selection-translation")).to_contain_text("не найден")
            folded = reader.evaluate("""async () => {
              const {dictionaryLookup} = await import("/static/dictionary-store.js");
              return dictionaryLookup("Straße");
            }""")
            assert folded[0]["translations"] == ["склонный"]
            context.set_offline(False)

            update = publish(directory, "предрасположенный")
            good = update.read_bytes()
            update.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
            resume.clear()
            home.reload()
            expect(home.locator("[data-dictionary-progress] span")).to_contain_text("Обновляем словарь")
            select_word(reader, "prone")
            expect(reader.locator("#selection-translation")).to_contain_text("склонный")
            resume.set()
            expect(home.get_by_role("status").filter(has_text="Предыдущая версия доступна")).to_be_visible()
            select_word(reader, "unknowns")
            select_word(reader, "prone")
            expect(reader.locator("#selection-translation")).to_contain_text("склонный")
            update.write_bytes(good)
            home.get_by_role("button", name="Повторить загрузку").click()
            expect(reader.locator("#selection-translation")).to_contain_text("предрасположенный")

            # An old reader restored from the back/forward cache still advertises revision A.
            # Its installer must consult the current manifest and never roll back revision B.
            reader.evaluate("""() => new Promise((resolve, reject) => {
              const timer = setTimeout(() => reject(new Error("No revision check")), 5000);
              let checked = false;
              function observe(event) {
                if (event.data.state?.phase === "checking") checked = true;
                if (checked && event.data.state?.phase === "idle") {
                  clearTimeout(timer);
                  navigator.serviceWorker.removeEventListener("message", observe);
                  resolve();
                }
              }
              navigator.serviceWorker.addEventListener("message", observe);
              dispatchEvent(new PageTransitionEvent("pageshow", {persisted: true}));
            })""")
            assert not queued
            check_saved_acute(reader, app)
            assert queued
            settings = context.new_page()
            settings.goto(origin + "/settings")
            settings.get_by_role("button", name="Удалить с устройства").click()
            expect(reader.locator("#highlight-dictionary")).to_contain_text("нужен словарь")
            expect(reader.locator("#highlight-translation")).to_have_text("острую")
            select_word(reader, "unknowns")
            expect(reader.locator("#selection-translation")).to_contain_text("нужен словарь")
            home.reload()
            expect(home.locator("[data-dictionary-control]")).to_be_hidden()
            assert sum(initial.name in path for path in requests) == 1
            assert sum(update.name in path for path in requests) == 2
            assert all("/api/quick-translation" not in path for path in requests)
            browser.close()
    finally:
        resume.set()
        server.shutdown()
        thread.join()
        server.server_close()
