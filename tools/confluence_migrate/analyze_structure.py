"""Step 1: work out the page hierarchy of a Confluence HTML export from its index.html.

Tries known structure patterns (learned in structure_patterns.json) first. If none
of them can confidently explain the export's index.html, it bails out with
status="needs_structure_agent" and dumps enough raw material for the
`structure-mapper` subagent to figure it out and teach the script a new pattern.

Usage:
    python analyze_structure.py --input <extract_dir> --plan <plan.json> \
        --patterns <structure_patterns.json>
"""
from __future__ import annotations

import argparse
import sys
import urllib.parse
from pathlib import Path

from bs4 import BeautifulSoup

from common import read_html, slugify, unique_path, write_json, load_structure_patterns

CONFIDENCE_THRESHOLD = 0.5


def find_index(extract_dir: Path) -> Path | None:
    for name in ("index.html", "Index.html", "index.htm"):
        p = extract_dir / name
        if p.exists():
            return p
    candidates = list(extract_dir.rglob("index.htm*"))
    return candidates[0] if candidates else None


def inventory_html_files(extract_dir: Path, index_path: Path) -> dict[str, Path]:
    """basename (lowercased) -> path, for every non-index html file in the export."""
    inv: dict[str, Path] = {}
    for p in extract_dir.rglob("*.htm*"):
        if p.resolve() == index_path.resolve():
            continue
        inv.setdefault(p.name.lower(), p)
    return inv


def find_attachments_dir(extract_dir: Path) -> str | None:
    for name in ("attachments", "images", "download", "assets"):
        p = extract_dir / name
        if p.is_dir():
            return name
    return None


def resolve_href(href: str, extract_dir: Path, index_path: Path, by_name: dict[str, Path]) -> Path | None:
    href = urllib.parse.unquote(href.split("#")[0].split("?")[0])
    if not href or href.startswith(("http://", "https://", "mailto:")):
        return None
    candidate = (index_path.parent / href).resolve()
    if candidate.exists() and candidate.is_file():
        return candidate
    return by_name.get(Path(href).name.lower())


def parse_ul(ul_tag, extract_dir: Path, index_path: Path, by_name: dict[str, Path]) -> list[dict]:
    nodes = []
    for li in ul_tag.find_all("li", recursive=False):
        a = li.find("a", href=True)
        if a is None:
            continue
        resolved = resolve_href(a["href"], extract_dir, index_path, by_name)
        nested_ul = li.find("ul", recursive=False)
        node = {
            "title": a.get_text(strip=True) or Path(a["href"]).stem,
            "href": a["href"],
            "resolved": str(resolved.relative_to(extract_dir)) if resolved else None,
            "children": parse_ul(nested_ul, extract_dir, index_path, by_name) if nested_ul else [],
        }
        nodes.append(node)
    return nodes


def try_nested_ul(soup, extract_dir, index_path, by_name):
    body = soup.body or soup
    top_uls = [ul for ul in body.find_all("ul") if ul.find_parent("ul") is None]
    if not top_uls:
        return None
    tree = []
    for ul in top_uls:
        tree.extend(parse_ul(ul, extract_dir, index_path, by_name))
    return tree


def try_flat_anchors(soup, extract_dir, index_path, by_name):
    body = soup.body or soup
    tree = []
    for a in body.find_all("a", href=True):
        resolved = resolve_href(a["href"], extract_dir, index_path, by_name)
        if resolved is None:
            continue
        tree.append({
            "title": a.get_text(strip=True) or Path(a["href"]).stem,
            "href": a["href"],
            "resolved": str(resolved.relative_to(extract_dir)),
            "children": [],
        })
    return tree


def count_nodes(tree: list[dict]) -> int:
    return sum(1 + count_nodes(n["children"]) for n in tree)


def count_resolved(tree: list[dict]) -> int:
    return sum((1 if n["resolved"] else 0) + count_resolved(n["children"]) for n in tree)


def max_depth(tree: list[dict], depth=1) -> int:
    if not tree:
        return depth - 1
    return max(max_depth(n["children"], depth + 1) for n in tree)


def score(tree: list[dict], total_files: int) -> float:
    if not tree or total_files == 0:
        return 0.0
    resolved = count_resolved(tree)
    total = count_nodes(tree)
    coverage = resolved / max(total_files, 1)
    precision = resolved / max(total, 1)
    depth_bonus = 0.1 if max_depth(tree) > 1 else 0.0
    return min(1.0, 0.6 * coverage + 0.3 * precision + depth_bonus)


PATTERN_FUNCS = {
    "nested-ul-tree": try_nested_ul,
    "flat-anchor-list": try_flat_anchors,
}


def assign_targets(tree: list[dict], extract_dir: Path, parent_dir: str, used_paths: set,
                    pages: list, parent_id: str | None):
    for node in tree:
        slug = slugify(node["title"])
        has_children = bool(node["children"])
        rel_dir = f"{parent_dir}/{slug}" if parent_dir else slug
        if has_children:
            target = unique_path(f"{rel_dir}/{slug}.md", used_paths)
        else:
            target = unique_path(f"{rel_dir}.md" if parent_dir else f"{slug}.md", used_paths)
        page_id = node["resolved"] or f"missing::{node['href']}"
        pages.append({
            "id": page_id,
            "title": node["title"],
            "source_file": node["resolved"],
            "target_path": target,
            "parent_id": parent_id,
            "orphan": False,
            "missing_source": node["resolved"] is None,
        })
        if has_children:
            assign_targets(node["children"], extract_dir, rel_dir, used_paths, pages, page_id)


def build_plan(extract_dir: Path, index_path: Path, tree: list[dict], pattern_name: str,
               confidence: float, by_name: dict) -> dict:
    used_paths: set = set()
    pages: list = []
    assign_targets(tree, extract_dir, "", used_paths, pages, None)

    referenced = {p["source_file"] for p in pages if p["source_file"]}
    orphans = [(name, path) for name, path in by_name.items() if str(path.relative_to(extract_dir)) not in referenced]
    for name, path in orphans:
        rel = str(path.relative_to(extract_dir))
        title = Path(name).stem.replace("_", " ").replace("-", " ")
        target = unique_path(f"unfiled/{slugify(title)}.md", used_paths)
        pages.append({
            "id": rel,
            "title": title,
            "source_file": rel,
            "target_path": target,
            "parent_id": None,
            "orphan": True,
            "missing_source": False,
        })

    top_level = [p for p in pages if p["parent_id"] is None and not p["orphan"]]
    if len(top_level) == 1 and not any(p["orphan"] for p in pages):
        home_id = top_level[0]["id"]
        for p in pages:
            if p["id"] == home_id:
                p["target_path"] = "home.md"
        synthesize_home = False
    else:
        synthesize_home = True

    attachments_dir = find_attachments_dir(extract_dir)

    return {
        "status": "ok",
        "pattern_used": pattern_name,
        "confidence": round(confidence, 3),
        "synthesize_home": synthesize_home,
        "attachments_dir": attachments_dir,
        "pages": pages,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--plan", required=True, type=Path)
    ap.add_argument("--patterns", required=True, type=Path)
    args = ap.parse_args()

    extract_dir = args.input.resolve()
    index_path = find_index(extract_dir)
    if index_path is None:
        write_json(args.plan, {"status": "error", "message": f"No index.html found under {extract_dir}"})
        print("ERROR: no index.html found", file=sys.stderr)
        sys.exit(2)

    by_name = inventory_html_files(extract_dir, index_path)
    soup = BeautifulSoup(read_html(index_path), "html.parser")
    patterns_cfg = load_structure_patterns(args.patterns)
    patterns = sorted(patterns_cfg["patterns"], key=lambda p: -p.get("success_count", 0))

    best = None
    for pat in patterns:
        func = PATTERN_FUNCS.get(pat["name"])
        if not func:
            continue
        tree = func(soup, extract_dir, index_path, by_name)
        if not tree:
            continue
        s = score(tree, len(by_name))
        if best is None or s > best[0]:
            best = (s, pat, tree)

    if best is None or best[0] < CONFIDENCE_THRESHOLD:
        write_json(args.plan, {
            "status": "needs_structure_agent",
            "extract_dir": str(extract_dir),
            "index_path": str(index_path),
            "best_confidence": best[0] if best else 0.0,
            "html_file_count": len(by_name),
            "html_files_sample": [str(p.relative_to(extract_dir)) for p in sorted(by_name.values(), key=str)][:40],
            "index_html_excerpt": read_html(index_path)[:8000],
        })
        print(f"NEEDS_STRUCTURE_AGENT confidence={best[0] if best else 0}", file=sys.stderr)
        sys.exit(3)

    conf, pat, tree = best
    plan = build_plan(extract_dir, index_path, tree, pat["name"], conf, by_name)
    write_json(args.plan, plan)

    for p in patterns_cfg["patterns"]:
        if p["name"] == pat["name"]:
            p["success_count"] = p.get("success_count", 0) + 1
    write_json(args.patterns, patterns_cfg)

    print(f"OK pattern={pat['name']} confidence={conf:.2f} pages={len(plan['pages'])}")


if __name__ == "__main__":
    main()
