from __future__ import annotations

from pathlib import Path

from support_webapp import identify, make_app

import articles_to_anki.cards.text as ref_cards_text


def test_web_only_serves_dictionary_packages(tmp_path: Path) -> None:
    client = make_app(tmp_path, DICTIONARY_PACKAGE_DIR=tmp_path / "absent").test_client()
    assert client.get("/dictionary/v1/manifest.json").status_code == 302
    dashboard = identify(client)
    assert 'data-dictionary-control="home"' in dashboard.text
    assert 'data-dictionary-control="settings"' in client.get("/settings").text
    assert client.get("/api/quick-translation?word=run").status_code == 404
    assert client.get("/dictionary/v1/manifest.json").status_code == 503


def test_selected_text_normalizes_line_break_hyphens_and_keeps_regular_hyphens() -> None:
    assert ref_cards_text.normalize_selected_text("inter-\nnational") == "international"
    assert ref_cards_text.normalize_selected_text("well-known") == "well-known"
    assert ref_cards_text.is_selectable_target("rule out")
    assert ref_cards_text.is_selectable_target("one two three")
    assert ref_cards_text.is_selectable_target("is of high quality")
    assert not ref_cards_text.is_selectable_target("one two three four five")
