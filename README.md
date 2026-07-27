# Confluence -> GitLab Wiki Migration

A reusable pipeline that converts a Confluence "Export space to HTML" extract
into a GitLab-wiki-ready Markdown tree, run as a Claude Code multi-agent
migration.

## How it's built

- **Deterministic core** (`tools/confluence_migrate/*.py`) does the actual
  HTML -> Markdown conversion, link rewriting, attachment copying, and
  validation. It's fast, cheap, and reproducible.
- **Two accumulating rule files** are the "self-optimizing" part:
  - `tools/confluence_migrate/structure_patterns.json` — strategies for
    reading a nav tree out of `index.html`.
  - `tools/confluence_migrate/rules.json` — declarative handlers for
    Confluence macros/classes (info panels, code blocks, expand sections,
    etc).
  Every migration you run adds to these files. Point the tool at a
  differently-shaped Confluence export later and it reuses everything it
  already learned, only asking an agent to fill genuinely new gaps.
- **Three subagents** (`.claude/agents/`) only get invoked when the
  deterministic scripts flag something they can't confidently handle:
  - `structure-mapper` — figures out `index.html`'s nav tree when the built-in
    parsers can't, and teaches them the new pattern.
  - `content-fixer` — resolves low-confidence pages (unknown macros, dead
    internal links, complex tables) by adding rules, not one-off hacks.
  - `qa-validator` — runs final validation, routes fixable problems back to
    `content-fixer`, and writes the migration report.
- **`/migrate-confluence`** (`.claude/commands/migrate-confluence.md`) is the
  orchestrator: it runs the scripts, spawns the three agents only when needed,
  and loops (bounded) until the output validates clean.

## Usage

1. Put the Confluence HTML export (the folder containing `index.html`) at
   `confluence-extract/` — or anywhere, and pass its path as the first
   argument to the command.
2. From a terminal, in this directory, run:
   ```
   claude --permission-mode acceptEdits
   ```
   then at the prompt type:
   ```
   /migrate-confluence
   ```
   (or `/migrate-confluence path/to/extract path/to/output` to override the
   defaults `confluence-extract` / `gitlab-wiki-output`).

   `acceptEdits` auto-approves file edits/writes so it doesn't stop after
   every step; a scoped allowlist in `.claude/settings.json` covers the Bash
   calls to the pipeline's own scripts too. If you want zero prompts at all
   (including for anything outside the allowlist, e.g. an output dir outside
   this project), launch with `--permission-mode bypassPermissions` instead —
   only do this in a sandboxed/disposable environment since it removes all
   safety checks.
3. Let it run. It will keep going through structure analysis, conversion,
   review-fixing, and validation on its own, and stop only when
   `gitlab-wiki-output/migration_report.md` (or wherever you pointed it) says
   the tree is clean, or after 3 fix rounds if some pages need a human.

## Output

`gitlab-wiki-output/` (or your chosen output dir) contains:
- `home.md` and nested `<slug>/<slug>.md` files mirroring the Confluence page
  hierarchy (GitLab wiki supports `/` in filenames for nested pages).
- `uploads/` with every image/attachment referenced by a page, relative-linked
  from the pages that use them.
- `migration_report.md` — page counts, confidence, and anything left to fix
  by hand.

This tool does **not** push anything to GitLab. Copy the contents of
`gitlab-wiki-output/` into a local clone of your project's
`<project>.wiki.git` repo (or point `--output` directly at that clone) and
commit/push yourself.

## Re-running / iterating

Safe to re-run any of the scripts individually while iterating — they're
idempotent and keyed by `target_path`, e.g. to reconvert one page after
editing `rules.json` by hand:
```
python tools/confluence_migrate/convert_page.py --input confluence-extract \
  --output gitlab-wiki-output --plan tools/confluence_migrate/state/plan.json \
  --rules tools/confluence_migrate/rules.json \
  --review tools/confluence_migrate/state/needs_review.json \
  --only Home-Page/Getting-Started.md
```
