---
description: Run the full Confluence HTML -> GitLab wiki migration end-to-end, spawning helper subagents only where the deterministic pipeline needs judgment.
---

Migrate a Confluence HTML export to GitLab-wiki-ready Markdown, end to end,
without pausing for approval between steps. Arguments (optional, space
separated): `$ARGUMENTS` — first token is the extract input dir (default
`confluence-extract`), second is the output dir (default
`gitlab-wiki-output`). Resolve both to absolute paths relative to the repo
root before use.

You are the orchestrator. Run scripts with Bash directly; only spawn a
subagent (via the Task/Agent tool, using the matching `subagent_type`) for the
three steps below that genuinely need judgment. Keep going through the whole
pipeline in one sitting — don't stop to ask "should I continue?" between
steps; the user launched this specifically so it runs unattended. Only stop
early if something is ambiguous in a way no reasonable default resolves (e.g.
the input dir has no `.html` files at all).

All scripts live in `tools/confluence_migrate/` and are run with `python
<script>.py` from that directory (use `cwd`/relative paths accordingly).
State files (`plan.json`, `rules.json`, `structure_patterns.json`,
`needs_review.json`, `conversion_status.json`, `validation.json`,
`migration_report.md`) live alongside the output dir's parent unless noted —
pick one consistent scratch location (e.g. `tools/confluence_migrate/state/`)
and reuse it across steps so subagents can find them.

## 1. Structure analysis

Run:
```
python analyze_structure.py --input <extract_dir> --plan <state>/plan.json --patterns structure_patterns.json
```
- Exit 0 → plan.json is ready, move to step 2.
- Exit 3 (`status: needs_structure_agent`) → spawn `structure-mapper` with the
  extract dir, plan.json path, and structure_patterns.json path. It will
  produce a usable plan.json itself (and try to teach the parser the new
  pattern for next time). Continue once plan.json has `status: ok`.
- Exit 2 (no index.html found) → stop and report this to the user; there's
  nothing to migrate without it.

## 2. Bulk conversion

Run:
```
python convert_page.py --input <extract_dir> --output <output_dir> --plan <state>/plan.json --rules rules.json --review <state>/needs_review.json
```
This converts every page and writes `home.md`. Check the printed "N need
review" count.

## 3. Fix low-confidence pages (loop, bounded)

While `<state>/needs_review.json` has a non-empty `items` list, for up to 3
rounds:
1. Spawn `content-fixer` with `needs_review.json`, `rules.json`, `plan.json`,
   the extract dir, and output dir. It edits rules/code and re-runs
   `convert_page.py --only ...` itself for the affected pages.
2. Re-run the full `convert_page.py` command from step 2 (no `--only`) to
   regenerate `needs_review.json` against the *current* rules for every page
   — a rule fixed for one page may also fix others that hadn't been
   individually flagged yet, and confirms nothing regressed.
3. If the review list stops shrinking round over round, stop looping (some
   items are genuine one-offs `content-fixer` already told you about) and move
   on to step 4 regardless.

## 4. Validate and finalize

Spawn `qa-validator` with the output dir, `plan.json`, `needs_review.json`,
and target paths for `migration_report.md` / `validation.json`. It runs
`validate.py`, routes anything fixable back through `content-fixer` itself
(bounded), and produces the final report.

## 5. Report to the user

Print a concise summary: total pages migrated, output directory path, whether
it's clean, and — if not — point at `migration_report.md` for what needs a
human. Remind the user that `gitlab-wiki-output/` is plain Markdown they can
copy into a cloned `<project>.wiki.git` repo (or point `--output` at that
clone directly next time) and commit/push themselves — this tool does not
push anything on its own.
