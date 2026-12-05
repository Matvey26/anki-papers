import shutil
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from werkzeug.serving import make_server


@contextmanager
def live_browser(app):
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as playwright:
        chrome = (shutil.which("google-chrome") or shutil.which("chromium")
                  or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        if not Path(chrome).is_file():
            chrome = playwright.chromium.executable_path
        if not Path(chrome).is_file():
            pytest.skip("Chromium is not installed")
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with playwright.chromium.launch(executable_path=chrome) as browser:
                yield browser, f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
