"""Lightweight locale loader and formatter shared by backend templates and errors."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from backend.app.config import LOCALES_DIR, load_languages_config


@lru_cache(maxsize=16)
def load_locale(lang_code: str) -> dict[str, Any]:
    cfg = load_languages_config()
    valid = {entry["code"] for entry in cfg["languages"]}
    code = lang_code if lang_code in valid else cfg["default"]
    path = LOCALES_DIR / f"{code}.json"
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def clear_locale_cache() -> None:
    load_locale.cache_clear()


def translate(lang_code: str, dotted_key: str, **params: Any) -> str:
    """Resolve a dotted key like 'rejection_reasons.missing_skill' and format placeholders."""
    data = load_locale(lang_code)
    node: Any = data
    for part in dotted_key.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            # Fall back to English if key is missing in target locale
            if lang_code != "en":
                return translate("en", dotted_key, **params)
            return dotted_key
    text = str(node)
    if params:
        try:
            return text.format(**params)
        except KeyError:
            return text
    return text
