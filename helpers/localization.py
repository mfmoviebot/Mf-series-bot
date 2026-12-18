"""Small JSON-based localization helper with deterministic English fallback."""
import json
from functools import lru_cache
from pathlib import Path

_LOCALE_DIR = Path(__file__).resolve().parents[1] / "locales"
_DEFAULT_LOCALE = "en"


@lru_cache(maxsize=32)
def _load(locale):
    path = _LOCALE_DIR / f"{locale}.json"
    try:
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def normalize_locale(locale):
    """Normalize Telegram-style locale codes to a supported filename stem."""
    if not isinstance(locale, str):
        return _DEFAULT_LOCALE
    value = locale.strip().replace("-", "_").split("_", 1)[0].lower()
    return value if value and value.isalpha() else _DEFAULT_LOCALE


def get_locale(locale="en"):
    """Return a fresh dictionary containing English defaults and locale overrides."""
    localized = _load(normalize_locale(locale))
    if normalize_locale(locale) == _DEFAULT_LOCALE:
        return dict(_load(_DEFAULT_LOCALE))
    return {**_load(_DEFAULT_LOCALE), **localized}


def translate(key, locale="en", **values):
    """Translate key; missing keys resolve to the key itself."""
    if not isinstance(key, str) or not key:
        raise ValueError("key must be a non-empty string")
    template = get_locale(locale).get(key, key)
    if not isinstance(template, str):
        return str(template)
    try:
        return template.format(**values)
    except (KeyError, ValueError):
        return template


_ = translate
