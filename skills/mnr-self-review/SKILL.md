---
name: mnr-self-review
description: >-
  This skill should be used when the user asks to "mnr self review", "self review
  and plan fixes", "run my review", "review then plan", or invokes
  /mnr-self-review.
  Runs tux-code-review, runs ponytail-review alongside the simplify agent,
  merges those findings, reports the full summary, then writes a plan to fix
  every issue. Does not edit code.
---

# MNR self-review

**Every branch review in our workflow runs the full tux parallel roster alongside ponytail-review, merges complexity findings before summarizing, and stops at the fix plan.**

## Requirements

Before producing a summary or fix plan, you MUST satisfy every requirement — no exceptions:

1. Run the full `enabled: true` `tux-code-review` roster (including `simplify`) — never substitute a single-pass review.
2. Launch `ponytail-review` in the **same parallel-agent turn** as the roster on the full, untruncated committed diff (`git diff {merge_base} {head_sha}`).
3. Merge `ponytail-review.md` into simplification findings **before** rendering the summary — never let ponytail reclassify correctness, security, architecture, or performance findings.
4. Render **both** mandatory summary tables (**Findings Summary** and **Findings**) plus **Items Requiring Attention**, **Overall Assessment**, and **Open PR** (`find-open-pr.sh`).
5. Write a fix plan covering **every** consolidated finding and **stop** — never edit application code or post PR comments without explicit approval.

Skipping any requirement produces incomplete reviews, dropped simplification cuts, or unauthorized edits.

## Prerequisites

- Skill `tux-review-workflows:tux-code-review` (tux-plugins `tux-review-workflows`)
- Skill `ponytail-review` (user or synced install)
- Skill `tux-review-workflows:tux-simplify-review` (via roster; never run standalone)

## Workflow

### 1. Run tux-code-review

Follow skill `tux-review-workflows:tux-code-review` from base detection through
specialist launch:

- Launch every reviewer with `enabled: true` in the roster — never substitute a
  single-pass review.
- Include **simplify** (`subagent_type: code-simplifier`, skill
  `tux-review-workflows:tux-simplify-review`, report `simplify-review.md`).
- If tux stops for an empty committed diff (or no committed changes to review),
  **stop immediately** — run no ponytail pass, no summary, and no fix plan.

### 2. Launch ponytail-review in the same turn

In the **same** parallel-agent message as the roster launches, launch one extra
agent that executes skill `ponytail-review` on the committed range only:

| Input | Value |
|-------|-------|
| Diff | `git diff {merge_base} {head_sha}` (full, untruncated) |
| Output | `.tux/code-reviews/{branch}/ponytail-review.md` |

Enforce the same dirty-tree rules as tux: warn when uncommitted paths exist;
never review working-tree diffs. Always run ponytail when the committed diff is
non-empty.

### 3. Consolidate tux findings

IMMEDIATELY after all specialists (including ponytail) finish, run the tux
consolidation steps from `tux-code-review`:

1. Read every expected roster report file plus `ponytail-review.md`.
2. Normalize → proximity consolidate → semantic merge per tux scripts into
   `consolidated.json`.

### 4. Merge ponytail into simplify before the summary

Fold `ponytail-review.md` into simplification findings **before** building the
summary tables. Keep ponytail complexity-only — never reclassify correctness,
security, architecture, or performance roster items.

| Case | Action |
|------|--------|
| Same file, same lines, same cut as a simplify item | One finding; keep the more specific replacement text |
| Ponytail-only cut (no matching simplify item) | Add to simplify/complexity presentation; tag source `ponytail` |
| Simplify item with no ponytail overlap | Keep unchanged |
| Non-simplify tux findings | Keep untouched |

When ponytail adds rows not yet in `consolidated.json`, append them with stable
IDs and include `ponytail` in **Sources**. When deduplicating, keep the entry
with a cited repo precedent or concrete replacement.

### 5. Present full review summary

Build the user-facing summary from post-merge `consolidated.json` using
`${CLAUDE_PLUGIN_ROOT}/references/tux-code-review-summary.md`:

- Always include **both** tables: **Findings Summary** and **Findings**.
- Always include **Items Requiring Attention** and **Overall Assessment**.
- List ponytail in **Reviewers Run** (e.g. `…, Simplify, Ponytail`).
- Run `find-open-pr.sh` before presenting; include **Open PR** per tux rules.
- Offer PR comment posting per tux step 6 — never post without explicit approval.

### 6. Write fix plan

IMMEDIATELY after the summary (and post-offer when applicable), produce a fix
plan for **every** finding still in the consolidated summary:

- Write one bullet per finding ID: location, severity, concrete change.
- Order Critical/High first, then Medium, then Low.
- Group related IDs when one change addresses multiple findings.
- Enter host plan mode (`SwitchMode` / plan tools) when the host provides it.
- **Stop after the plan** — never edit application code in this turn unless the
  user explicitly asks in a follow-up message.

## Common Mistakes

| Mistake | Result | Fix |
|---------|--------|-----|
| Skipping the full tux roster for a single-pass review | Missed security, architecture, and bug findings | Always launch every `enabled: true` reviewer |
| Launching ponytail in a second turn after the roster | Added wall-clock latency and split context | Always launch ponytail in the same parallel message as the roster |
| Truncating diffs passed to ponytail or roster specialists | Blind spots and false positives on cut code | Never truncate `git diff {merge_base} {head_sha}` |
| Rendering the summary before merging ponytail into simplify | Duplicate complexity findings and stale IDs | Always fold `ponytail-review.md` into `consolidated.json` first |
| Letting ponytail override correctness, security, architecture, or performance findings | Real defects hidden or misclassified | Never reclassify non-simplify findings with ponytail |
| Editing application code or posting PR comments in the same turn | Unapproved mutations before user review | Always deliver summary + fix plan and stop |
