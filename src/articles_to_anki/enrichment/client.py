"""enrichment / client."""
from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from typing import Any, TypeVar

from articles_to_anki.enrichment.prompts import DEEPSEEK_MODEL_PREFIX, OPENROUTER_URL


def _post_json(payload: dict[str, Any], api_key: str) -> dict[str, Any]:
    request = urllib.request.Request(
        OPENROUTER_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/local/articles-to-anki",
            "X-Title": "Articles to Anki",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"OpenRouter HTTP {exc.code}: {error_body[:1000]}"
        ) from exc
    return json.loads(body)


def _strip_json_code_fence(content: str) -> str:
    stripped = content.strip()
    match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.DOTALL)
    return match.group(1) if match else stripped


def _apply_model_generation_config(
    payload: dict[str, Any],
    *,
    model: str,
    temperature: float,
) -> None:
    if not model.startswith("openai/gpt-5.6-luna"):
        payload["temperature"] = temperature
    if model.partition(":")[0] == "z-ai/glm-5.3-flash":
        # GLM defaults to maximum effort when the budget is unspecified.
        payload["reasoning"] = {"effort": "low", "exclude": True}
    elif model.startswith(DEEPSEEK_MODEL_PREFIX):
        payload["reasoning"] = {"effort": "none"}


_Result = TypeVar("_Result")


def post_validated(payload: dict[str, Any], api_key: str, parse: Callable[[str], _Result]) -> _Result:
    """Try a second provider if the completion fails schema or content checks."""
    for attempt in range(2):
        result = _post_json(payload, api_key)
        try:
            content = result["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("OpenRouter returned no structured text")
            return parse(_strip_json_code_fence(content))
        except (KeyError, IndexError, TypeError, ValueError):
            if attempt:
                raise
            provider = result.get("provider")
            if isinstance(provider, str) and provider.strip():
                # Completions report display names, whereas routing accepts provider slugs.
                aliases = {"Mancer 2": "mancer", "OpenInference": "open-inference", "InferenceNet": "inference-net"}
                slug = aliases.get(provider) or re.sub(r"[^a-z0-9/-]+", "-", provider.lower()).strip("-")
                prefs = payload.get("provider", {})
                payload = {**payload, "provider": {**prefs, "ignore": [*prefs.get("ignore", []), slug]}}
    raise RuntimeError("No valid structured completion")
