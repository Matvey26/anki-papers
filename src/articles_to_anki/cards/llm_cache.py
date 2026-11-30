"""cards / llm_cache."""
from __future__ import annotations

import fcntl
import hashlib
import json
from pathlib import Path
from typing import Any

from articles_to_anki.cards.clusters import MissingApiKeyError
from articles_to_anki.enrichment.clusters import analyse_cluster_assignment
from articles_to_anki.enrichment.prompts import CLUSTER_SYSTEM_PROMPT
from articles_to_anki.enrichment.contexts import approve_context_candidates
from articles_to_anki.storage.files import replace_managed_file
from articles_to_anki.models import ClusterAnalysis, ClusterCandidate, ContextCandidate


def _llm_cache_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "caches"


def _read_cache_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _store_result(path: Path, key: str, value: Any) -> None:
    # Only lock the read/modify/write of the cached response, never the model call.
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cache = _read_cache_file(path)
        cache[key] = value
        replace_managed_file(path, json.dumps(cache, ensure_ascii=False).encode())


def cluster_analysis_cached(
    cache_dir: Path,
    user_id: int,
    *,
    model: str,
    target: str,
    normalized_target: str,
    sentence: str,
    candidates: list[Any],
    api_key: str | None,
) -> tuple[ClusterAnalysis, bool]:
    """Analyse one highlight into a semantic cluster, reusing cached results.

    The cache is keyed by the exact model inputs, so repeated enrichments and
    deck rebuilds never pay for the same LLM call twice. Returns the analysis
    and whether it came from the cache.
    """
    if any(isinstance(candidate, dict) for candidate in candidates):
        candidates = [
            ClusterCandidate.model_validate(candidate) for candidate in candidates
        ]
    key_payload = json.dumps(
        {
            "model": model,
            "prompt": CLUSTER_SYSTEM_PROMPT,
            "target": target,
            "normalized_target": normalized_target,
            "sentence": sentence,
            "candidates": [
                candidate.model_dump(exclude_defaults=True) for candidate in candidates
            ],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    key = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()
    path = cache_dir / f"cluster-analysis-{user_id}.json"
    cache = _read_cache_file(path)
    cached = cache.get(key)
    if cached is not None:
        try:
            return ClusterAnalysis.model_validate(cached), True
        except Exception:
            pass
    if not api_key:
        raise MissingApiKeyError
    analysis = analyse_cluster_assignment(
        target,
        normalized_target,
        sentence,
        candidates,
        api_key=api_key,
        model=model,
    )
    _store_result(path, key, analysis.model_dump())
    return analysis, False


def context_approval_cached(
    cache_dir: Path,
    user_id: int,
    *,
    model: str,
    leader: str,
    definition: str,
    translations: list[str],
    known_contexts: list[str],
    candidates: list[ContextCandidate],
    api_key: str | None,
) -> set[str] | None:
    """Approve mined article contexts, reusing cached decisions by content."""
    key_payload = json.dumps(
        {
            "model": model,
            "leader": leader,
            "definition": definition,
            "translations": translations,
            "known_contexts": known_contexts,
            "candidates": [
                {"id": item.id, "surface": item.surface, "sentence": item.sentence}
                for item in candidates
            ],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    key = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()
    path = cache_dir / f"context-approval-{user_id}.json"
    cache = _read_cache_file(path)
    cached = cache.get(key)
    if cached is not None:
        return set(cached)
    if not api_key:
        return None
    approved = approve_context_candidates(
        leader=leader,
        definition=definition,
        translations=translations,
        known_contexts=known_contexts,
        candidates=candidates,
        api_key=api_key,
        model=model,
    )
    _store_result(path, key, sorted(approved))
    return approved
