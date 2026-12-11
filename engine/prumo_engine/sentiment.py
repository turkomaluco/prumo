"""Classificação de sentimento financeiro em português (contexto, nunca sinal de operação).

- Quando `PRUMO_FINBERT_ENABLED=true` e `transformers`/`torch` estiverem instalados, usa
  `lucas-leme/FinBERT-PT-BR` com carregamento lazy (fora do caminho crítico de execução).
- Caso contrário, usa fallback léxico determinístico ultrarrápido (< 0.05 ms/manchete),
  explicitamente rotulado como `engine: "lexicon_fallback"`.
"""
from __future__ import annotations

import os
import re
import threading
from typing import Any

_FINBERT_MODEL_ID = os.getenv("PRUMO_FINBERT_MODEL", "lucas-leme/FinBERT-PT-BR")
_pipeline_lock = threading.Lock()
_finbert_pipeline: Any = None
_finbert_error: str | None = None

_POSITIVE_TERMS = (
    "alta", "sobe", "subiu", "avança", "avanço", "cresce", "crescimento", "recorde",
    "superávit", "alívio", "otimismo", "acordo", "corte de juros", "desacelera inflação",
    "rally", "gains", "surge", "beats", "rebound", "growth",
)
_NEGATIVE_TERMS = (
    "queda", "cai", "caiu", "recua", "recuo", "tombo", "desaba", "crise", "déficit",
    "recessão", "inflação acelera", "sanções", "guerra", "tarifas", "calote", "risco fiscal",
    "plunge", "crash", "selloff", "sell-off", "tumble", "recession", "default", "hike",
)
_POS_RE = re.compile("|".join(r"(?<!\w)" + re.escape(t) + r"(?!\w)" for t in _POSITIVE_TERMS))
_NEG_RE = re.compile("|".join(r"(?<!\w)" + re.escape(t) + r"(?!\w)" for t in _NEGATIVE_TERMS))


def sentiment_status() -> dict[str, Any]:
    enabled = os.getenv("PRUMO_FINBERT_ENABLED", "false").lower() == "true"
    return {
        "finbert_enabled": enabled,
        "model_id": _FINBERT_MODEL_ID,
        "finbert_loaded": _finbert_pipeline is not None,
        "finbert_error": _finbert_error,
        "fallback_available": True,
        "in_execution_critical_path": False,
        "orders_enabled": False,
        "disclaimer": "Tag de sentimento é contexto de atenção; nunca é sinal de compra/venda.",
    }


def _load_finbert():
    global _finbert_pipeline, _finbert_error
    if _finbert_pipeline is not None or _finbert_error is not None:
        return _finbert_pipeline
    with _pipeline_lock:
        if _finbert_pipeline is not None or _finbert_error is not None:
            return _finbert_pipeline
        try:
            from transformers import pipeline  # type: ignore[import-not-found]
            _finbert_pipeline = pipeline("sentiment-analysis", model=_FINBERT_MODEL_ID, tokenizer=_FINBERT_MODEL_ID)
        except Exception as exc:  # noqa: BLE001
            _finbert_error = str(exc)
            _finbert_pipeline = None
    return _finbert_pipeline


def _lexicon_score(text: str) -> dict[str, Any]:
    lowered = text.casefold()
    pos = len(_POS_RE.findall(lowered))
    neg = len(_NEG_RE.findall(lowered))
    total = pos + neg
    if total == 0:
        return {"label": "NEUTRO", "score": 0.5, "engine": "lexicon_fallback"}
    if pos > neg:
        return {"label": "POSITIVO", "score": round(min(0.95, 0.5 + 0.15 * (pos - neg)), 4), "engine": "lexicon_fallback"}
    if neg > pos:
        return {"label": "NEGATIVO", "score": round(min(0.95, 0.5 + 0.15 * (neg - pos)), 4), "engine": "lexicon_fallback"}
    return {"label": "NEUTRO", "score": 0.5, "engine": "lexicon_fallback"}


def classify_sentiment(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()[:512]
    if not cleaned:
        return {"label": "NEUTRO", "score": 0.0, "engine": "empty", "context_only": True, "orders_enabled": False}
    if os.getenv("PRUMO_FINBERT_ENABLED", "false").lower() == "true":
        pipe = _load_finbert()
        if pipe is not None:
            try:
                res = pipe(cleaned)[0]
                raw_label = str(res.get("label", "NEUTRO")).upper()
                mapped = "POSITIVO" if "POS" in raw_label else ("NEGATIVO" if "NEG" in raw_label else "NEUTRO")
                return {
                    "label": mapped,
                    "score": round(float(res.get("score", 0.0)), 4),
                    "engine": _FINBERT_MODEL_ID,
                    "context_only": True,
                    "orders_enabled": False,
                }
            except Exception:  # noqa: BLE001
                pass
    return {**_lexicon_score(cleaned), "context_only": True, "orders_enabled": False}
