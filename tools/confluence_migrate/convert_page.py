"""Step 2: convert every page in plan.json from Confluence HTML to GitLab-flavoured Markdown.

Driven by a small declarative rule set (rules.json) so that most Confluence
macros/quirks are handled by *data*, not new code. Anything the rules can't
explain gets flagged into needs_review.json for the `content-fixer` subagent,
which teaches the rules a new pattern (or patches the one-off page directly)
and triggers a targeted re-run via --only.

Usage:
    python convert_page.py --input <extract_dir> --output <output_dir> \
        --plan <plan.json> --rules <rules.json> --review <needs_review.json> \
        [--only target_path1,target_path2,...] [--confidence-threshold 0.85]
"""
from __future__ import annotations

import argparse
import re
import shutil
import urllib.parse
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString

from common import read_html, read_json, write_json, load_rules, relative_link

STATUS_FILE_NAME = "conversion_status.json"


def render_children(node, ctx) -> str:
    return "".join(render_node(child, ctx) for child in node.children)


def detect_language(node) -> str:
    classes = list(node.get("class") or [])
    parent = node.parent
    if parent is not None and hasattr(parent, "get"):
        classes += list(parent.get("class") or [])
    class_str = " ".join(classes)
    m = re.search(r"brush:\s*([a-zA-Z0-9_+-]+)", class_str)
    if m:
        return m.group(1)
    m = re.search(r"language-([a-zA-Z0-9_+-]+)", class_str)
    if m:
        return m.group(1)
    return ""


def resolve_local(href: str, ctx) -> Path | None:
    if not href:
        return None
    href_clean = urllib.parse.unquote(href.split("#")[0].split("?")[0])
    if not href_clean or href_clean.startswith(("http://", "https://", "mailto:", "data:", "tel:")):
        return None
    candidate = (ctx["source_path"].parent / href_clean).resolve()
    if not candidate.exists():
        return None
    try:
        candidate.relative_to(ctx["extract_dir"])
    except ValueError:
        return None
    return candidate


def copy_asset(local: Path, ctx) -> str:
    rel_from_extract = local.relative_to(ctx["extract_dir"])
    dest = ctx["output_dir"] / "uploads" / rel_from_extract
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copy2(local, dest)
    return relative_link(ctx["current_target"], f"uploads/{rel_from_extract.as_posix()}")


def apply_handler(node, handler: dict, ctx) -> str:
    t = handler["type"]
    if t == "drop":
        return ""
    if t == "unwrap":
        return render_children(node, ctx)
    if t in ("blockquote_label", "callout"):
        label = handler.get("label", "Note")
        inner = render_children(node, ctx).strip()
        if not inner:
            return ""
        lines = inner.splitlines()
        lines[0] = f"**{label}:** {lines[0]}"
        quoted = "\n".join(f"> {l}" if l else ">" for l in lines)
        return f"{quoted}\n\n"
    if t == "fenced_code":
        code_node = node if node.name in ("pre", "code") else (node.find(["pre", "code"]) or node)
        lang = handler.get("language") or detect_language(code_node) or detect_language(node)
        code_text = code_node.get_text()
        return f"```{lang}\n{code_text.rstrip()}\n```\n\n"
    if t == "details":
        summary_node = node.find(["h1", "h2", "h3", "h4", "h5", "h6", "strong", "b"])
        summary_text = summary_node.get_text(strip=True) if summary_node else handler.get("summary", "Details")
        inner = render_children(node, ctx).strip()
        return f"<details>\n<summary>{summary_text}</summary>\n\n{inner}\n\n</details>\n\n"
    if t == "toc":
        return "[[_TOC_]]\n\n"
    if t == "raw_html":
        return f"\n{str(node)}\n\n"
    return render_children(node, ctx)


def match_handler(node, ctx) -> dict | None:
    classes = node.get("class") or []
    candidates = []
    for key, handler in ctx["rules"]["class_handlers"].items():
        key_classes = key.split()
        if key_classes and all(kc in classes for kc in key_classes):
            candidates.append((len(key_classes), handler))
    if candidates:
        # Most specific (most required classes) wins, e.g. "code panel" beats "panel".
        candidates.sort(key=lambda c: -c[0])
        return candidates[0][1]
    return ctx["rules"]["tag_handlers"].get(node.name)


def render_table(node, ctx) -> str:
    rows = node.find_all("tr")
    has_span = any(
        cell.has_attr("rowspan") or cell.has_attr("colspan")
        for row in rows for cell in row.find_all(["td", "th"])
    )
    if has_span or not rows:
        ctx["unknown"].append({
            "reason": "table-with-span-or-empty",
            "tag": "table",
            "classes": node.get("class") or [],
            "snippet": str(node)[:800],
        })
        return f"\n{str(node)}\n\n"

    grid = []
    ncols = 0
    for row in rows:
        cells = row.find_all(["td", "th"], recursive=False)
        texts = [render_children(c, ctx).strip().replace("\n", " ").replace("|", "\\|") for c in cells]
        grid.append(texts)
        ncols = max(ncols, len(texts))
    if not grid or ncols == 0:
        return ""
    for r in grid:
        r += [""] * (ncols - len(r))

    lines = ["| " + " | ".join(grid[0]) + " |", "| " + " | ".join(["---"] * ncols) + " |"]
    for r in grid[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines) + "\n\n"


def render_list(node, ctx, indent: int = 0) -> str:
    ordered = node.name == "ol"
    lines = []
    idx = 1
    for li in node.find_all("li", recursive=False):
        nested = li.find(["ul", "ol"], recursive=False)
        parts = []
        for child in li.children:
            if child is nested:
                continue
            parts.append(render_node(child, ctx))
        content = "".join(parts).strip()
        bullet = f"{idx}." if ordered else "-"
        prefix = "  " * indent
        content_lines = content.splitlines() or [""]
        lines.append(f"{prefix}{bullet} {content_lines[0]}")
        for extra in content_lines[1:]:
            lines.append(f"{prefix}   {extra}" if extra.strip() else "")
        if nested is not None:
            nested_md = render_list(nested, ctx, indent + 1).rstrip("\n")
            lines.append(nested_md)
        idx += 1
    return "\n".join(lines) + "\n\n"


def render_link(node, ctx) -> str:
    href = node.get("href", "")
    text = render_children(node, ctx).strip() or href
    if not href:
        return text
    if href.startswith(("http://", "https://", "mailto:", "tel:")) or href.startswith("#"):
        return f"[{text}]({href})"

    href_clean = urllib.parse.unquote(href.split("#")[0].split("?")[0])
    local = None
    rel_key = None
    try:
        local = (ctx["source_path"].parent / href_clean).resolve()
        rel_key = str(local.relative_to(ctx["extract_dir"])).replace("\\", "/")
    except Exception:
        local = None

    if rel_key and rel_key in ctx["link_map"]:
        rel = relative_link(ctx["current_target"], ctx["link_map"][rel_key])
        return f"[{text}]({rel})"

    basename_key = Path(href_clean).name.lower() if href_clean else None
    if basename_key and basename_key in ctx["basename_map"]:
        rel = relative_link(ctx["current_target"], ctx["basename_map"][basename_key])
        return f"[{text}]({rel})"

    if local is not None and local.exists():
        try:
            local.relative_to(ctx["extract_dir"])
            rel = copy_asset(local, ctx)
            return f"[{text}]({rel})"
        except ValueError:
            pass

    ctx["unresolved_links"].append({"href": href, "text": text})
    return f"[{text}]({href})"


def render_image(node, ctx) -> str:
    src = node.get("src", "")
    alt = node.get("alt") or "image"
    local = resolve_local(src, ctx)
    if local is None:
        return f"![{alt}]({src})\n\n" if src else ""
    rel = copy_asset(local, ctx)
    return f"![{alt}]({rel})\n\n"


BLOCK_UNWRAP_TAGS = {"html", "head", "body", "div", "span", "section", "article", "main", "font", "center"}


def render_node(node, ctx) -> str:
    if isinstance(node, NavigableString):
        if ctx.get("in_pre"):
            return str(node)
        text = str(node).replace("\xa0", " ")
        return re.sub(r"[ \t]+", " ", text)

    if node.name is None:
        return render_children(node, ctx)

    handler = match_handler(node, ctx)
    if handler:
        return apply_handler(node, handler, ctx)

    name = node.name
    if name in BLOCK_UNWRAP_TAGS:
        classes = node.get("class") or []
        if name in ("div", "span") and classes:
            ctx["unknown"].append({
                "reason": "unhandled-macro-class",
                "tag": name,
                "classes": classes,
                "snippet": str(node)[:500],
            })
        return render_children(node, ctx)
    if name == "p":
        inner = render_children(node, ctx).strip()
        return f"{inner}\n\n" if inner else ""
    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        level = int(name[1])
        inner = render_children(node, ctx).strip()
        return f"{'#' * level} {inner}\n\n" if inner else ""
    if name in ("strong", "b"):
        inner = render_children(node, ctx).strip()
        return f"**{inner}**" if inner else ""
    if name in ("em", "i"):
        inner = render_children(node, ctx).strip()
        return f"*{inner}*" if inner else ""
    if name == "br":
        return "  \n"
    if name == "hr":
        return "\n---\n\n"
    if name == "code":
        return f"`{node.get_text()}`"
    if name == "pre":
        lang = detect_language(node)
        return f"```{lang}\n{node.get_text().rstrip()}\n```\n\n"
    if name in ("ul", "ol"):
        return render_list(node, ctx)
    if name == "a" and node.has_attr("href"):
        return render_link(node, ctx)
    if name == "img":
        return render_image(node, ctx)
    if name == "table":
        return render_table(node, ctx)
    if name == "blockquote":
        inner = render_children(node, ctx).strip()
        quoted = "\n".join(f"> {l}" if l else ">" for l in inner.splitlines())
        return f"{quoted}\n\n"
    if name in ("strike", "del", "s"):
        inner = render_children(node, ctx).strip()
        return f"~~{inner}~~" if inner else ""

    ctx["unknown"].append({
        "reason": "unhandled-tag",
        "tag": name,
        "classes": node.get("class") or [],
        "snippet": str(node)[:500],
    })
    return render_children(node, ctx)


def collapse_blank_lines(text: str) -> str:
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def convert_one(page: dict, extract_dir: Path, output_dir: Path, rules: dict,
                 link_map: dict, basename_map: dict) -> dict:
    source_path = extract_dir / page["source_file"]
    html = read_html(source_path)
    soup = BeautifulSoup(html, "html.parser")

    content_root = None
    for sel in rules["content_selectors"]:
        found = soup.select_one(sel)
        if found:
            content_root = found
            break
    if content_root is None:
        content_root = soup.body or soup

    for sel in rules["strip_selectors"]:
        for el in content_root.select(sel):
            el.decompose()

    ctx = {
        "rules": rules,
        "link_map": link_map,
        "basename_map": basename_map,
        "extract_dir": extract_dir,
        "source_path": source_path,
        "current_target": page["target_path"],
        "output_dir": output_dir,
        "unknown": [],
        "unresolved_links": [],
    }

    body_md = collapse_blank_lines(render_children(content_root, ctx))
    if not body_md.lstrip().startswith("# "):
        body_md = f"# {page['title']}\n\n{body_md}"

    out_path = output_dir / page["target_path"]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(body_md, encoding="utf-8")

    penalty = 0.12 * len(ctx["unknown"]) + 0.05 * len(ctx["unresolved_links"])
    confidence = max(0.0, 1.0 - penalty)

    return {
        "title": page["title"],
        "source_file": page["source_file"],
        "target_path": page["target_path"],
        "confidence": round(confidence, 3),
        "unknown": ctx["unknown"][:10],
        "unresolved_links": ctx["unresolved_links"][:10],
    }


def generate_home(plan: dict, output_dir: Path) -> None:
    if not plan.get("synthesize_home"):
        return
    by_parent: dict = {}
    by_id = {p["id"]: p for p in plan["pages"]}
    for p in plan["pages"]:
        by_parent.setdefault(p["parent_id"], []).append(p)

    lines = ["# Home", "", "Migrated from Confluence. Top-level pages:", ""]

    def render_branch(parent_id, depth):
        for p in by_parent.get(parent_id, []):
            if p["orphan"]:
                continue
            indent = "  " * depth
            link = p["target_path"]
            lines.append(f"{indent}- [{p['title']}]({link})")
            render_branch(p["id"], depth + 1)

    render_branch(None, 0)

    orphans = [p for p in plan["pages"] if p["orphan"]]
    if orphans:
        lines += ["", "## Unfiled pages", ""]
        for p in orphans:
            lines.append(f"- [{p['title']}]({p['target_path']})")

    (output_dir / "home.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--plan", required=True, type=Path)
    ap.add_argument("--rules", required=True, type=Path)
    ap.add_argument("--review", required=True, type=Path)
    ap.add_argument("--only", default=None, help="comma-separated target_paths to reconvert")
    ap.add_argument("--confidence-threshold", type=float, default=0.85)
    args = ap.parse_args()

    extract_dir = args.input.resolve()
    output_dir = args.output.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    plan = read_json(args.plan)
    if plan is None or plan.get("status") != "ok":
        raise SystemExit("plan.json missing or not status=ok; run analyze_structure.py first")

    rules = load_rules(args.rules)

    link_map = {}
    basename_map = {}
    for p in plan["pages"]:
        if p.get("source_file"):
            key = p["source_file"].replace("\\", "/")
            link_map[key] = p["target_path"]
            basename_map.setdefault(Path(p["source_file"]).name.lower(), p["target_path"])

    only = set(args.only.split(",")) if args.only else None
    pages = [p for p in plan["pages"] if not p.get("missing_source")]
    if only:
        pages = [p for p in pages if p["target_path"] in only or p["id"] in only]

    status_path = args.review.parent / STATUS_FILE_NAME
    status = read_json(status_path, default={})

    for page in pages:
        result = convert_one(page, extract_dir, output_dir, rules, link_map, basename_map)
        status[page["target_path"]] = result

    generate_home(plan, output_dir)
    write_json(status_path, status)

    review_items = [v for v in status.values() if v["confidence"] < args.confidence_threshold]
    write_json(args.review, {"threshold": args.confidence_threshold, "items": review_items})

    print(f"Converted {len(pages)} page(s). {len(review_items)} need review (confidence < {args.confidence_threshold}).")


if __name__ == "__main__":
    main()
