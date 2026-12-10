---
name: mnr-pr-comments
description: >-
  This skill should be used when the user asks to "respond to all open PR
  comments", "respond to PR comments", "address PR comments", "handle PR
  feedback", "check PR comments", "resolve bot PR comments", or invokes
  /mnr-pr-comments.
  Fetches unresolved inline review threads and actionable top-level comments on
  the current branch's open PR, verifies each concern against the codebase,
  proposes fixes and replies for approval, then applies/commits/pushes approved
  fixes, posts replies citing the commit SHA, resolves bot-only threads, and
  leaves human threads unresolved.
---

# MNR PR comments

**Every PR review response in our workflow verifies comments against actual code, gets explicit approval before mutating anything, pushes fixes before replying, resolves bot-only threads, and leaves human threads open.**

## Requirements

Before editing code, running git write commands, or posting to GitHub, you MUST satisfy every requirement — no exceptions:

1. Always use authenticated `gh` CLI via `scripts/pr_comments.py` (following `tux-review-workflows:tux-gh-transport` when installed) — never call GitHub MCP, GitKraken MCP, or raw `curl`.
2. Verify every unresolved inline thread and actionable top-level comment against actual code, callers, and tests — never accept or dismiss a concern on faith.
3. Present the full proposal packet (PR header, summary table, per-item verification, proposed fixes, verbatim draft replies) and **stop for explicit approval** — never edit files, commit, push, reply, or resolve before approval.
4. Commit and push approved fixes **before** posting replies so every cited short commit SHA exists on the remote PR.
5. Always resolve bot-only threads (`can_auto_resolve == true`) after replying (both fixed and rebutted items), and **never** resolve human-authored or human-joined threads (`can_auto_resolve == false`) unless the user explicitly overrides that specific thread.

Skipping any requirement causes unverified fixes, broken SHA citations, or prematurely closed human discussions.

## Prerequisites & GitHub transport

- **Bundled helper**: `scripts/pr_comments.py` next to this `SKILL.md`.
- **Transport**: Follow `tux-review-workflows:tux-gh-transport` when installed.
  Always use authenticated `gh` CLI (via `scripts/pr_comments.py` or plain `gh`)
  — never call GitHub MCP, GitKraken MCP, or raw `curl`.
- **Sandbox fallback**: Run the first live `gh` / `pr_comments.py` call in the
  default shell. If stderr contains `GH_SANDBOX_BLOCKED`, retry once with
  unsandboxed execution (`BypassSandbox: true` / host escape). If an unsandboxed
  retry still fails or elevation is declined, stop and report immediately — never
  run `gh auth login` and never switch to MCP.

## Workflow

### 1. Fetch the open PR and comments

Run the helper from the target repository root:

```bash
python3 <skill_dir>/scripts/pr_comments.py fetch
```

- **Exit 1 (`found: false`)**: No open PR matches the current branch or `HEAD`.
  Report that and **stop immediately**.
- **No unresolved threads and no top-level comments**: Report that the PR has
  no open comments and **stop immediately**.
- **Repo state check**: Run `git status -sb` and check `head_matches_local` in
  the JSON output. Always warn prominently if the working tree has uncommitted
  edits or if local `HEAD` differs from the PR's `headRefOid` (unpushed commits
  or unpulled remote commits).

### 2. Verify each comment against the codebase

Inspect every item thoroughly — never take reviewer claims on faith, and never
dismiss a concern without checking callers, types, and tests.

1. **Unresolved inline threads (`review_threads`)**:
   - Read the referenced file (`path` around `startLine`/`line` or
     `originalLine`), the `diff_hunk`, related callers, and existing tests.
   - If `isOutdated` is `true`, check whether current `HEAD` already fixed or
     removed the code in question.
   - If `comments_truncated` is `true`, fetch the remaining thread comments
     before deciding.
2. **Top-level PR comments (`top_level_comments`)**:
   - Inspect all `issue_comment` and non-empty `review_body` items.
   - Exclude pure automation noise (CI status badges, preview deploy links,
     coverage reports, CodeRabbit/Copilot PR summary walkthroughs, or pure
     LGTM/approval notes with no requests or questions).
   - Surface every actionable top-level comment (review summaries with requests,
     reviewer questions, merge/release asks) and mark each as `Top-level
     (cannot be resolved)`.
3. **Classify each actionable item**:
   - `Valid`: Real bug, missing edge case, test gap, or concrete improvement.
   - `Partially valid`: Core concern holds, or a simpler/scoped fix is required.
   - `Not valid`: Reviewer misread context, constraint is already handled
     elsewhere, or finding is outdated against current code. Cite exact
     file/line evidence.
   - `Needs input`: Ambiguous product/design tradeoff requiring the user's call.
   - `Awaiting reviewer`: `last_comment_by_viewer` is already `true` and no new
     reviewer reply arrived since (surface for awareness; set default action to
     `Skip` unless the user asks to follow up).
4. **Draft fixes and replies**:
   - For `Valid` / `Partially valid`: specify the minimal code fix (files,
     functions, tests to add/update) and draft a concise reply citing
     `<commit-sha>` as a placeholder where the fix commit will go.
   - For `Not valid`: draft a polite, concise, evidence-backed reply explaining
     why no code change is needed.
   - **Resolution plan**:
     - `can_auto_resolve == true` (bot-only thread, including threads where the
       only human replies are from `viewer_login` / `pr_author_login`): mark
       **Resolve** after replying — both for fixed items and rebutted false
       positives.
     - `can_auto_resolve == false` (human-authored thread, or bot thread where
       another human reviewer joined): mark **Leave unresolved**.

### 3. Present the proposal and pause for approval

Hard stop before any file edit, git commit/push, or GitHub reply/resolve call.
Present one complete proposal packet:

1. **PR Header**: `#<number>` — title, URL, branch → base, and any dirty-tree or
   `head_matches_local == false` warning.
2. **Summary Table**:

   | # | Kind & Location | Author | Verdict | Action | Resolution |
   |---|-----------------|--------|---------|--------|------------|
   | 1 | `src/foo.py:42` | `cursor[bot]` (bot) | Valid | Fix + Reply | Resolve |
   | 2 | `src/bar.py:18` | `alice` (human) | Not valid | Reply only | Leave unresolved |
   | 3 | Top-level review | `alice` (human) | Needs input | Reply only | Top-level (cannot be resolved) |

3. **Per-Item Details**: For each item, include:
   - Comment summary + link
   - Verification finding (concrete file/symbol/behavior observed)
   - Proposed code fix (when fixing)
   - Draft reply (verbatim text, using `<commit-sha>` placeholder when fixing)
4. **Approval Prompt**: Ask the user to approve proceeding (apply fixes, run
   checks, commit & push, post replies, resolve bot-only threads), or specify
   edits, items to skip, or explicit resolution overrides.

### 4. Execute approved changes

Proceed only after explicit user approval:

1. **Apply approved code fixes & verify locally**:
   - Edit only the approved changes.
   - Run the repository's targeted tests, typecheck, and/or linter for the
     touched files. If checks fail, fix or stop and report before committing or
     pushing.
2. **Commit and push before posting replies**:
   - When any code fixes were applied, stage only the modified files (never run
     `git add -A` blindly over unrelated dirty files), commit (e.g. `Address PR
     review comments`), and `git push` the current branch.
   - If `git push` fails, **stop and report** — never post replies claiming a
     fix is pushed when it is not on the remote.
   - Capture `short_sha=$(git rev-parse --short HEAD)` and replace `<commit-sha>`
     in every approved reply draft with `$short_sha`.
3. **Post replies and resolve bot-only threads**:
   - For each approved inline thread with `can_auto_resolve == true`:
     ```bash
     python3 <skill_dir>/scripts/pr_comments.py reply \
       --thread-id "<thread_id>" --resolve --body-stdin <<'EOF'
     <final reply text>
     EOF
     ```
   - For each approved inline thread with `can_auto_resolve == false` (human or
     human-joined):
     ```bash
     python3 <skill_dir>/scripts/pr_comments.py reply \
       --thread-id "<thread_id>" --body-stdin <<'EOF'
     <final reply text>
     EOF
     ```
     Pass `--resolve --force-resolve` **only** when the user explicitly asked to
     resolve that specific human thread during approval.
   - For each approved actionable top-level comment:
     ```bash
     python3 <skill_dir>/scripts/pr_comments.py comment \
       --pr "<number>" --body-stdin <<'EOF'
     @<author> <reply or brief quote for context>
     EOF
     ```
4. **Completion summary**: Report the pushed commit SHA (when fixes were
   committed) and a final table listing each item, posted reply URL, and
   whether the thread was resolved or left unresolved.

## Common Mistakes

| Mistake | Result | Fix |
|---------|--------|-----|
| Fetching REST `/pulls/{pr}/comments` instead of GraphQL | Missing `isResolved` status and thread IDs; resolved threads reappear | Always use `scripts/pr_comments.py fetch` |
| Editing code, committing, or posting replies before user approval | Unwanted code changes and irreversible GitHub comments | Always present the proposal packet and stop for explicit approval |
| Resolving a human-authored or human-joined thread | Prematurely closes reviewer discussions and hides open feedback | Never pass `--force-resolve` unless explicitly ordered by the user |
| Leaving a bot-only thread unresolved after replying | Stale bot noise blocks merge readiness | Always pass `--resolve` on bot-only threads, including false positives |
| Refusing to resolve a bot thread after replying to it yourself | Bot threads stay open unnecessarily | Always rely on `can_auto_resolve` (`viewer_login` / `pr_author_login` are excluded) |
| Posting `"Fixed in <sha>"` before `git push` succeeds | Broken or non-existent commit SHA cited on GitHub | Always commit and `git push` first, then read `git rev-parse --short HEAD` |
| Switching to GitHub/GitKraken MCP or running `gh auth login` on `GH_SANDBOX_BLOCKED` | Unsupported transport or bogus reauth prompt | Always retry once unsandboxed per `tux-gh-transport` and fail closed |
| Passing empty `--cursor=` in ad-hoc GraphQL calls | GitHub GraphQL pagination query fails | Always omit null cursors via `scripts/pr_comments.py` |
