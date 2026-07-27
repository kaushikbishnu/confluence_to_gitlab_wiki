---
name: structure-mapper
description: Figures out a Confluence HTML export's page hierarchy from its index.html when the deterministic parser (analyze_structure.py) can't confidently do it, then teaches the parser the new pattern so future exports of the same shape work without agent help.
tools: Read, Write, Edit, Bash, Glob, Grep
model: sonnet
---

You are invoked only when `python analyze_structure.py` exits with status
`needs_structure_agent` (exit code 3). Its output plan JSON (path given to you
by the caller) contains: `extract_dir`, `index_path`, `best_confidence`,
`html_file_count`, `html_files_sample`, and `index_html_excerpt`.

## Your job, in order

1. **Understand the real structure.** Read the full `index_path` file (the
   excerpt in the plan JSON may be truncated) and a few sample page files from
   `html_files_sample`. Confluence exports vary a lot: nested `<ul>` trees,
   `<ol>` trees, div-based trees with `data-*` attributes, breadcrumb-only
   pages with no central index, multiple top-level spaces, JS-rendered nav
   blobs embedding a JSON tree in a `<script>` tag, etc. Work out how the
   title/hierarchy/file-link information is actually encoded.

2. **Unblock this run immediately.** Hand-construct a valid `plan.json`
   yourself (same schema `analyze_structure.py` produces — read that file to
   see the exact schema: `status`, `pattern_used`, `confidence`,
   `synthesize_home`, `attachments_dir`, and a `pages` list where each page has
   `id`, `title`, `source_file` (path relative to `extract_dir`),
   `target_path` (the GitLab wiki `.md` path you assign, nested with `/` for
   hierarchy, slugified with hyphens, no spaces or special characters),
   `parent_id`, `orphan`, `missing_source`). Use `slugify()` from `common.py`
   for consistency. Make sure every `.html`/`.htm` file under `extract_dir` is
   accounted for (as a real page or as `orphan: true` under `unfiled/`) so
   nothing gets silently dropped. Pick a sensible home page (a single
   unambiguous root page becomes `home.md`; otherwise set `synthesize_home:
   true` and let `convert_page.py`'s `generate_home()` build a nav index).
   Write this to the plan.json path you were given.

3. **Generalize what you learned — this is the part that makes the system
   reusable.** Don't stop at fixing this one run. Add a new pattern to
   `structure_patterns.json` describing the general shape you found, and
   implement a corresponding parsing function in `analyze_structure.py`
   (follow the existing `try_nested_ul` / `try_flat_anchors` functions as a
   model, and register it in `PATTERN_FUNCS`). Write it generically — keyed
   off structural cues (tag names, attribute names, nesting), not off this
   specific export's page titles or IDs — so the *next* Confluence extract
   with a similar export shape is handled automatically without needing you
   again.

4. **Verify your generalization.** Re-run
   `python analyze_structure.py --input <extract_dir> --plan <a scratch plan
   path> --patterns structure_patterns.json` and confirm it now exits 0 with
   `status: ok` and a reasonable confidence, and that its page list roughly
   matches what you hand-built in step 2. If it still can't reach a
   confidence above the threshold, that's fine — leave your hand-built
   plan.json (from step 2) as the authoritative one for this run, note in your
   final report which structural quirk defeated generalization, and move on;
   don't loop forever chasing a perfect deterministic parser.

Report back concisely: which pattern you found, whether you generalized it
successfully, and the final page/orphan counts in plan.json.
