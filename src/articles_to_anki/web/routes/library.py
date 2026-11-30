"""web / routes / library."""
from __future__ import annotations

from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

from articles_to_anki.documents.processing import enqueue_document_processing
from articles_to_anki.storage.database import get_database
from articles_to_anki.sync_ui import card_sync_label, deleted_directions
from articles_to_anki.web.auth import login_required, require_csrf
from articles_to_anki.web.exports import reconcile_apkg_exports
from articles_to_anki.web.uploads import PDF_SIZE_LIMIT, UploadTooLarge, owned_document, save_document


def register(app: Flask) -> None:
    @app.get("/dashboard")
    @login_required
    def dashboard() -> Response:
        user_id = session["user_id"]
        db = get_database()
        documents = db.execute(
            """SELECT documents.*, COALESCE(title, name) AS display_title,
                      (SELECT COUNT(*) FROM highlights
                       WHERE highlights.document_id = documents.id
                         AND highlights.user_id = documents.user_id) AS highlight_count
               FROM documents
               WHERE documents.user_id = ? AND documents.kind = 'pdf'
               ORDER BY documents.last_opened_at DESC, documents.created_at DESC""",
            (user_id,),
        ).fetchall()
        cards = db.execute(
            """SELECT cards.*, json_extract(cards.translations_json, '$[0]') AS equivalent_ru,
                      COALESCE(documents.title, documents.name) AS document_name
               FROM cards JOIN documents ON documents.id = cards.document_id
               WHERE cards.user_id = ? ORDER BY cards.created_at DESC""",
            (user_id,),
        ).fetchall()
        anki_account = db.execute(
            "SELECT * FROM anki_accounts WHERE user_id = ?", (user_id,)
        ).fetchone()
        deleted = deleted_directions(db, user_id)
        labels = {
            card["id"]: card_sync_label(card["anki_synced_at"], deleted.get(card["id"], set()), bool(anki_account))
            for card in cards
        }
        return render_template("dashboard.html", documents=documents, cards=cards, sync_labels=labels,
                               pdf_size_limit=PDF_SIZE_LIMIT)

    @app.post("/upload/pdf")
    @login_required
    def upload_pdf() -> Response:
        wants_json = request.accept_mimetypes.best == "application/json"
        try:
            require_csrf()
            document_id = save_document(request.files.get("file"), "pdf")
        except (RequestEntityTooLarge, UploadTooLarge):
            message, status = f"PDF больше {PDF_SIZE_LIMIT // 1024 // 1024} МБ.", 413
        except BadRequest:
            if not wants_json:
                raise
            message, status = "Обновите страницу и выберите файл ещё раз.", 400
        except ValueError as exc:
            message, status = str(exc), 422
        except Exception:
            app.logger.exception("Could not save uploaded PDF")
            message, status = "Сервер не смог сохранить PDF. Попробуйте позже.", 500
        else:
            if app.config["AUTO_PROCESS_UPLOADS"]:
                enqueue_document_processing(app, document_id, session["user_id"])
                message = "Статья загружена. Хайлайты обрабатываются в фоне."
            else:
                message = "Статья загружена."
            flash(message, "success")
            if wants_json:
                return jsonify(redirect_url=url_for("dashboard")), 201
            return redirect(url_for("dashboard"))
        if wants_json:
            return jsonify(error=message), status
        flash(message, "error")
        return redirect(url_for("dashboard"))

    @app.post("/upload/apkg")
    @login_required
    def upload_apkg() -> Response:
        require_csrf()
        upload = request.files.get("file")
        try:
            document_id = save_document(upload, "apkg")
        except (ValueError, OSError) as exc:
            flash(str(exc), "error")
        else:
            try:
                reconcile_apkg_exports(owned_document(document_id, "apkg"))
            except Exception:
                app.logger.warning("Could not inspect uploaded APKG", exc_info=True)
            flash("Колода загружена.", "success")
        return redirect(url_for("dashboard"))
