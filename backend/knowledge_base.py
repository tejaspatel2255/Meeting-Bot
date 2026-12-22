import json
import os
import re

_GLOSSARIES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "glossaries")
SUPPORTED_INDUSTRIES = ("manufacturing", "construction", "financial_services")


def normalize_industry(industry: str) -> str:
    """Normalizes industry names like 'Financial Services' -> 'financial_services'."""
    return (industry or "").strip().lower().replace(" ", "_")


def _load_default_glossaries() -> dict[str, dict[str, dict[str, str]]]:
    """Loads per-industry glossary JSON files from backend/glossaries/."""
    loaded: dict[str, dict[str, dict[str, str]]] = {}
    if not os.path.isdir(_GLOSSARIES_DIR):
        return loaded

    for filename in sorted(os.listdir(_GLOSSARIES_DIR)):
        if not filename.endswith(".json"):
            continue
        industry_key = normalize_industry(filename[:-5])
        path = os.path.join(_GLOSSARIES_DIR, filename)
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            continue
        clean_entries: dict[str, dict[str, str]] = {}
        for term, info in raw.items():
            if isinstance(info, dict):
                clean_entries[str(term)] = {
                    "full_form": str(info.get("full_form") or term),
                    "plain_english": str(info.get("plain_english") or ""),
                }
        loaded[industry_key] = clean_entries
    return loaded


JARGON_DB: dict[str, dict[str, dict[str, str]]] = _load_default_glossaries()


def reload_glossaries() -> dict[str, dict[str, dict[str, str]]]:
    """Reloads default JSON glossary files from disk."""
    global JARGON_DB
    JARGON_DB = _load_default_glossaries()
    return JARGON_DB


def _merge_industry_terms(
    industry: str,
    custom_terms: list[dict] | dict | None = None,
) -> dict[str, dict[str, str]]:
    """Merges default JSON terms with optional user-defined custom terms (custom wins)."""
    normalized = normalize_industry(industry)
    merged: dict[str, dict[str, str]] = {
        term: dict(info) for term, info in JARGON_DB.get(normalized, {}).items()
    }
    if not custom_terms:
        return merged

    upper_to_key = {k.upper(): k for k in merged}
    items = (
        [{"term": k, **v} for k, v in custom_terms.items()]
        if isinstance(custom_terms, dict)
        else custom_terms
    )
    for item in items:
        if not isinstance(item, dict):
            continue
        term_industry = normalize_industry(item.get("industry") or normalized)
        if term_industry and term_industry != normalized:
            continue
        term_name = str(item.get("term") or "").strip()
        if not term_name:
            continue
        existing_key = upper_to_key.get(term_name.upper())
        if existing_key and existing_key != term_name:
            merged.pop(existing_key, None)
        merged[term_name] = {
            "full_form": str(item.get("full_form") or term_name).strip() or term_name,
            "plain_english": str(item.get("plain_english") or "").strip(),
        }
        upper_to_key[term_name.upper()] = term_name

    return merged


def get_glossary_entries(
    industry: str,
    custom_terms: list[dict] | dict | None = None,
) -> list[dict]:
    """Returns sorted glossary entry records indicating default vs custom source."""
    normalized = normalize_industry(industry)
    defaults = JARGON_DB.get(normalized, {})
    custom_map: dict[str, dict] = {}
    if isinstance(custom_terms, dict):
        for k, v in custom_terms.items():
            custom_map[str(k).upper()] = {"term": str(k), **(v if isinstance(v, dict) else {})}
    elif isinstance(custom_terms, list):
        for item in custom_terms:
            if not isinstance(item, dict):
                continue
            item_ind = normalize_industry(item.get("industry") or normalized)
            if item_ind != normalized:
                continue
            t = str(item.get("term") or "").strip()
            if t:
                custom_map[t.upper()] = item

    merged = _merge_industry_terms(normalized, custom_terms)
    entries = []
    for term in sorted(merged.keys(), key=lambda s: s.lower()):
        info = merged[term]
        upper = term.upper()
        custom_meta = custom_map.get(upper)
        is_default = any(d.upper() == upper for d in defaults.keys())
        entries.append({
            "id": custom_meta.get("id") if custom_meta else None,
            "industry": normalized,
            "term": term,
            "full_form": info["full_form"],
            "plain_english": info["plain_english"],
            "is_custom": bool(custom_meta),
            "overrides_default": bool(custom_meta and is_default),
        })
    return entries


def lookup(
    term: str,
    industry: str,
    custom_terms: list[dict] | dict | None = None,
) -> dict | None:
    """Case-insensitive lookup of a jargon term in an industry, including custom terms."""
    if not term or not industry:
        return None
    industry_db = _merge_industry_terms(industry, custom_terms)
    if not industry_db:
        return None

    term_upper = term.strip().upper()
    for db_term, entry in industry_db.items():
        if db_term.upper() == term_upper:
            return entry
    return None


def scan_for_jargon(
    text: str,
    industry: str,
    custom_terms: list[dict] | dict | None = None,
) -> list[dict]:
    """
    Scans transcript text for jargon terms in the specified industry (defaults + custom).
    Returns [{"term": "...", "full_form": "...", "plain_english": "..."}].
    """
    if not text or not industry:
        return []
    industry_db = _merge_industry_terms(industry, custom_terms)
    if not industry_db:
        return []

    matches = []
    sorted_terms = sorted(industry_db.keys(), key=len, reverse=True)
    for term in sorted_terms:
        pattern = re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)
        if pattern.search(text):
            entry = industry_db[term]
            matches.append({
                "term": term,
                "full_form": entry["full_form"],
                "plain_english": entry["plain_english"],
            })
    return matches


def get_all_terms(
    industry: str,
    custom_terms: list[dict] | dict | None = None,
) -> list[str]:
    """Returns all jargon terms registered for the specified industry (defaults + custom)."""
    if not industry:
        return []
    industry_db = _merge_industry_terms(industry, custom_terms)
    return list(industry_db.keys())
