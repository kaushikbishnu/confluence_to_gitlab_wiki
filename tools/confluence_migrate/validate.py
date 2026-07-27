"""Step 3: validate the generated GitLab wiki tree and write a migration report.

Checks:
  - every planned page produced an .md file
  - home.md exists
  - every relative markdown link / image resolves to a real file in the output tree
  - no leftover confidence-review items
  - no leftover .html links (a sign a link failed to resolve during conversion)

Usage:
    python validate.py --output <output_dir> --plan <plan.json> \
        --review <needs_review.json> --report <migration_report.md> \
        --result <validation.json>

Exit code 0 = clean, 1 = issues remain (see report).
"""
from __future__ import annotations

import argparse
import re
import urllib.parse
from pathlib import Path

from common import read_json, write_json

LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def check_links(output_dir: Path) -> list[dict]:
    broken = []
    for md_file in output_dir.rglob("*.md"):
        text = md_file.read_text(encoding="utf-8", errors="replace")
        for m in LINK_RE.finditer(text):
            target = m.group(1).strip()
            if not target or target.startswith(("http://", "https://", "mailto:", "#", "tel:")):
                continue
            target_clean = urllib.parse.unquote(target.split("#")[0])
            if not target_clean:
                continue
            resolved = (md_file.parent / target_clean).resolve()
            try:
                resolved.relative_to(output_dir.resolve())
            except ValueError:
                continue  # points outside output tree, not our concern
            if not resolved.exists():
                broken.append({
                    "file": str(md_file.relative_to(output_dir)),
                    "link": target,
                    "reason": "target-not-found",
                })
            elif resolved.suffix == ".html":
                broken.append({
                    "file": str(md_file.relative_to(output_dir)),
                    "link": target,
                    "reason": "still-points-to-html-source",
                })
    return broken


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--plan", required=True, type=Path)
    ap.add_argument("--review", required=True, type=Path)
    ap.add_argument("--report", required=True, type=Path)
    ap.add_argument("--result", required=True, type=Path)
    args = ap.parse_args()

    output_dir = args.output.resolve()
    plan = read_json(args.plan, default={})
    review = read_json(args.review, default={"items": []})
    status = read_json(args.review.parent / "conversion_status.json", default={})

    missing_pages = []
    for p in plan.get("pages", []):
        if p.get("missing_source"):
            continue
        if not (output_dir / p["target_path"]).exists():
            missing_pages.append(p["target_path"])

    home_exists = (output_dir / "home.md").exists()
    broken_links = check_links(output_dir)
    review_items = review.get("items", [])

    total_pages = len([p for p in plan.get("pages", []) if not p.get("missing_source")])
    converted = len(status)
    avg_confidence = round(sum(v["confidence"] for v in status.values()) / converted, 3) if converted else 0.0

    clean = not missing_pages and home_exists and not broken_links and not review_items

    result = {
        "clean": clean,
        "total_pages": total_pages,
        "converted": converted,
        "average_confidence": avg_confidence,
        "home_exists": home_exists,
        "missing_pages": missing_pages,
        "broken_links": broken_links,
        "remaining_review_items": review_items,
    }
    write_json(args.result, result)

    lines = [
        "# Confluence -> GitLab Wiki Migration Report",
        "",
        f"- Total pages in plan: **{total_pages}**",
        f"- Converted: **{converted}**",
        f"- Average confidence: **{avg_confidence}**",
        f"- home.md present: **{home_exists}**",
        f"- Missing pages: **{len(missing_pages)}**",
        f"- Broken links: **{len(broken_links)}**",
        f"- Pages still needing review: **{len(review_items)}**",
        "",
    ]
    if missing_pages:
        lines += ["## Missing pages", ""] + [f"- {p}" for p in missing_pages] + [""]
    if broken_links:
        lines += ["## Broken links", ""]
        lines += [f"- `{b['file']}` -> `{b['link']}` ({b['reason']})" for b in broken_links]
        lines += [""]
    if review_items:
        lines += ["## Pages needing review (low confidence)", ""]
        for item in review_items:
            lines.append(f"- `{item['target_path']}` (confidence {item['confidence']}) "
                         f"- {len(item.get('unknown', []))} unhandled element(s), "
                         f"{len(item.get('unresolved_links', []))} unresolved link(s)")
        lines += [""]
    if clean:
        lines += ["Migration looks clean. No further action required.", ""]

    args.report.write_text("\n".join(lines), encoding="utf-8")
    print(f"{'CLEAN' if clean else 'ISSUES FOUND'} - see {args.report}")
    raise SystemExit(0 if clean else 1)


if __name__ == "__main__":
    main()
