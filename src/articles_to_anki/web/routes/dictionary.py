"""Serve versioned browser dictionary resources. No word lookups run in Flask."""
from __future__ import annotations

import json
import re
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_from_directory

from articles_to_anki.web.auth import login_required


def register(app: Flask) -> None:
    directory = Path(app.config["DICTIONARY_PACKAGE_DIR"]) / "v1"

    def manifest() -> dict | None:
        try:
            release = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (
            isinstance(release, dict)
            and release.get("format") == 1
            and re.fullmatch("[0-9a-f]{64}", str(release.get("revision")))
            and isinstance(release.get("bytes"), int)
            and release["bytes"] > 0
        ):
            return release
        return None

    @app.context_processor
    def dictionary_context() -> dict:
        if request.endpoint in {"settings", "dashboard", "article"}:
            return {"dictionary_release": manifest() or {}}
        return {}

    @app.get("/dictionary/v1/manifest.json")
    @login_required
    def dictionary_manifest() -> Response:
        current = manifest()
        if current is None:
            abort(503)
        response = jsonify(current)
        response.cache_control.no_store = True
        return response

    @app.get("/dictionary/v1/<revision>.gz")
    @login_required
    def dictionary_package(revision: str) -> Response:
        if not re.fullmatch("[0-9a-f]{64}", revision):
            abort(404)
        return send_from_directory(directory, f"{revision}.gz", mimetype="application/gzip")

    @app.get("/dictionary/v1/worker.js")
    def dictionary_worker() -> Response:
        return send_from_directory(app.static_folder, "dictionary-worker.js", max_age=0)
