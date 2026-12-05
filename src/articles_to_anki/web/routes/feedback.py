"""Receive a bug report or suggestion from any site page."""
from __future__ import annotations

import hmac
import io
import uuid
from datetime import UTC, datetime

from flask import Flask, jsonify, request, session
from PIL import Image
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

from articles_to_anki.storage.database import get_database
from articles_to_anki.storage.feedback import FeedbackConflict, GuestFeedbackLimit, Screenshot, save_feedback
from articles_to_anki.web.auth import require_csrf

MAX_FILES = 5
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_MESSAGE = 8000
IMAGE_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


def read_screenshot(upload: FileStorage) -> Screenshot:
    content = upload.stream.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise RequestEntityTooLarge
    try:
        with Image.open(io.BytesIO(content), formats=list(IMAGE_TYPES)) as image:
            media_type = IMAGE_TYPES[image.format]
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError("Не удалось прочитать скриншот. Выберите изображение PNG, JPEG или WebP.") from exc
    name = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(char for char in name if char.isprintable()).strip()[:200] or "Скриншот"
    return Screenshot(name, media_type, content)


def read_submission() -> tuple[str, str, str, str, list[Screenshot]]:
    try:
        report_id = str(uuid.UUID(request.form.get("id", "")))
    except ValueError as exc:
        raise ValueError("Не удалось распознать номер сообщения.") from exc
    kind = request.form.get("kind", "")
    message = request.form.get("message", "").strip()
    page = request.form.get("page", "").partition("?")[0].partition("#")[0]
    if kind not in {"bug", "idea"}:
        raise ValueError("Выберите тип сообщения.")
    if len(message) > MAX_MESSAGE:
        raise ValueError(f"Описание должно быть не длиннее {MAX_MESSAGE} символов.")
    if page and (len(page) > 500 or not page.startswith("/") or page.startswith("//") or not page.isprintable()):
        raise ValueError("Не удалось определить страницу.")
    uploads = [file for file in request.files.getlist("screenshots") if file.filename]
    if len(uploads) > MAX_FILES:
        raise ValueError(f"Можно приложить до {MAX_FILES} скриншотов.")
    if not message and not uploads:
        raise ValueError("Добавьте описание или скриншот.")
    return report_id, kind, message, page, [read_screenshot(upload) for upload in uploads]


def register(app: Flask) -> None:
    app.jinja_env.globals["feedback_limits"] = {
        "files": MAX_FILES, "file_bytes": MAX_FILE_BYTES, "message": MAX_MESSAGE,
        "accept": ",".join(IMAGE_TYPES.values()),
    }

    @app.post("/api/feedback")
    def submit_feedback():
        request.max_content_length = MAX_FILES * MAX_FILE_BYTES + 128 * 1024
        request.max_form_parts = MAX_FILES + 8
        try:
            require_csrf(header=True)
        except BadRequest:
            return jsonify(error="Обновите страницу и повторите отправку."), 400
        try:
            report_id, kind, message, page, screenshots = read_submission()
        except RequestEntityTooLarge:
            return jsonify(error=f"Слишком большая загрузка. Каждый скриншот должен быть не больше {MAX_FILE_BYTES // 1048576} МБ."), 413
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

        timestamp = datetime.now(UTC)
        user_id = session.get("user_id")
        guest_bucket = None
        if user_id is None:
            # Count anonymous uploads per address and day without storing the address.
            source = f"{timestamp.date()}:{request.remote_addr}".encode()
            key = app.secret_key.encode() if isinstance(app.secret_key, str) else app.secret_key
            guest_bucket = hmac.digest(key, source, "sha256").hex()
        try:
            created = save_feedback(
                get_database(), report_id=report_id, user_id=user_id, guest_bucket=guest_bucket,
                kind=kind, message=message, page=page, created_at=timestamp.isoformat(),
                screenshots=screenshots,
            )
        except GuestFeedbackLimit:
            return jsonify(error="Сегодня отправлено слишком много сообщений. Войдите или попробуйте завтра."), 429
        except FeedbackConflict:
            return jsonify(error="Не удалось подтвердить отправку. Попробуйте ещё раз."), 409
        return jsonify(id=report_id), 201 if created else 200
