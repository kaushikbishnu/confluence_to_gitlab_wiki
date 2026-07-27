"""Shared helpers for the Confluence -> GitLab wiki migration pipeline."""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=False)
        f.write("\n")


def read_html(path: Path) -> str:
    """Confluence HTML exports are sometimes UTF-8, sometimes cp1252. Try both."""
    raw = path.read_bytes()
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


_SLUG_STRIP_RE = re.compile(r"[^\w\- ]+", re.UNICODE)
_SLUG_WS_RE = re.compile(r"[\s_]+")


def slugify(title: str, *, max_len: int = 80) -> str:
    """Turn a Confluence page title into a safe GitLab-wiki path segment.

    GitLab wiki filenames become URL segments, so we avoid characters that
    need escaping (/, #, ?, %, quotes, backslash) and collapse whitespace to
    hyphens, matching typical GitLab wiki authoring conventions.
    """
    title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    title = _SLUG_STRIP_RE.sub("", title).strip()
    title = _SLUG_WS_RE.sub("-", title)
    title = title.strip("-") or "untitled"
    return title[:max_len].rstrip("-") or "untitled"


def unique_path(target_path: str, used: set[str]) -> str:
    """Disambiguate a target .md path if two source pages slugify identically."""
    if target_path not in used:
        used.add(target_path)
        return target_path
    stem, _, ext = target_path.rpartition(".")
    n = 2
    while f"{stem}-{n}.{ext}" in used:
        n += 1
    new_path = f"{stem}-{n}.{ext}"
    used.add(new_path)
    return new_path


def relative_link(from_path: str, to_path: str) -> str:
    """Compute a relative markdown link between two output-tree paths (posix-style)."""
    import os
    from_dir = str(Path(from_path).parent)
    rel_str = os.path.relpath(to_path, start=from_dir if from_dir != "." else ".")
    return rel_str.replace("\\", "/")


DEFAULT_RULES = {
    "version": 1,
    "content_selectors": [
        "#main-content",
        "div.wiki-content",
        "div#content",
        "article",
        "body",
    ],
    "strip_selectors": [
        "#breadcrumb-section",
        ".breadcrumbs",
        "#labels-section",
        ".pageSectionHeader",
        "#footer",
        "#footer-logo",
        ".page-metadata",
        ".conf-macro-render-legacy",
        "#comments-section",
        ".comment",
        "#likes-and-labels-container",
    ],
    "class_handlers": {
        "toc-macro": {"type": "toc"},
        "confluence-information-macro-information": {"type": "callout", "label": "Note"},
        "confluence-information-macro-note": {"type": "callout", "label": "Note"},
        "confluence-information-macro-warning": {"type": "callout", "label": "Warning"},
        "confluence-information-macro-tip": {"type": "callout", "label": "Tip"},
        "panel": {"type": "callout", "label": "Note"},
        "code panel": {"type": "fenced_code"},
        "syntaxhighlighter": {"type": "fenced_code"},
        "expand-container": {"type": "details"},
        "table-wrap": {"type": "unwrap"},
    },
    "tag_handlers": {
        "script": {"type": "drop"},
        "style": {"type": "drop"},
        "noscript": {"type": "drop"},
    },
}


DEFAULT_STRUCTURE_PATTERNS = {
    "version": 1,
    "patterns": [
        {
            "name": "nested-ul-tree",
            "success_count": 0,
            "root_selector": "body",
            "list_item_selector": "li",
            "description": "Classic Confluence HTML export: index.html contains nested <ul><li><a> trees.",
        },
        {
            "name": "flat-anchor-list",
            "success_count": 0,
            "root_selector": "body",
            "list_item_selector": "a[href]",
            "description": "Fallback: a flat list of <a href> links with no nesting.",
        },
    ],
}


def load_rules(rules_path: Path) -> dict:
    rules = read_json(rules_path)
    if rules is None:
        rules = json.loads(json.dumps(DEFAULT_RULES))
        write_json(rules_path, rules)
    return rules


def load_structure_patterns(path: Path) -> dict:
    patterns = read_json(path)
    if patterns is None:
        patterns = json.loads(json.dumps(DEFAULT_STRUCTURE_PATTERNS))
        write_json(path, patterns)
    return patterns
