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

Inspect the current branch's open pull request for unresolved review threads and
actionable top-level comments, verify each concern against actual code, propose
fixes and replies for user approval, and execute approved changes cleanly.

## Prerequisites & GitHub transport

- **Bundled helper**: `scripts/pr_comments.py` next to this `SKILL.md`.
- **Transport**: Follow `tux-review-workflows:tux-gh-transport` when installed.
  Always use authenticated `gh` CLI (via `scripts/pr_comments.py` or plain `gh`)
  — never call GitHub MCP, GitKraken MCP, or raw `curl`.
- **Sandbox fallback**: Run the first live `gh` / `pr_comments.py` call in the
  default shell. If stderr contains `GH_SANDBOX_BLOCKED`, retry once with
  unsandboxed execution (`BypassSandbox: true` / host escape). If an unsandboxed
  retry still fails or elevation is declined, stop and report without running
  `gh auth login` or switching to MCP.

## Workflow

### 1. Fetch the open PR and comments

Run the helper from the target repository root:

```bash
python3 <skill_dir>/scripts/pr_comments.py fetch
```

- **Exit 1 (`found: false`)**: No open PR matches the current branch or `HEAD`.
  Report that and stop.
- **No unresolved threads and no top-level comments**: Report that the PR has
  no open comments and stop.
- **Repo state check**: Run `git status -sb` and check `head_matches_local` in
  the JSON output. Warn prominently if the working tree has uncommitted edits or
  if local `HEAD` differs from the PR's `headRefOid` (unpushed commits or
  unpulled remote commits).

### 2. Verify each comment against the codebase

Inspect every item thoroughly — do not take reviewer claims on faith, and do not
dismiss valid concerns without checking callers, types, and tests.

1. **Unresolved inline threads (`review_threads`)**:
   - Read the referenced file (`path` around `startLine`/`line` or
     `originalLine`), the `diff_hunk`, related callers, and existing tests.
   - If `isOutdated` is `true`, check whether current `HEAD` already fixed or
     removed the code in question.
   - If `comments_truncated` is `true`, note that older thread replies were
     truncated or fetch the full thread before deciding.
2. **Top-level PR comments (`top_level_comments`)**:
   - Review `issue_comment` and non-empty `review_body` items.
   - Filter out pure automation noise (CI status badges, preview deploy links,
     coverage reports, CodeRabbit/Copilot PR summary walkthroughs, or pure
     LGTM/approval notes with no requests or questions).
   - Surface every actionable top-level comment (review summaries with requests,
     reviewer questions, merge/release asks). Mark them `Top-level (cannot be
     resolved)`.
3. **Classify each actionable item**:
   - `Valid`: Real bug, missing edge case, test gap, or concrete improvement.
   - `Partially valid`: Core concern holds, or a simpler/scoped fix is better.
   - `Not valid`: Reviewer misread context, constraint already handled
     elsewhere, or outdated against current code. Cite exact file/line evidence.
   - `Needs input`: Ambiguous product/design tradeoff requiring the user's call.
   - `Awaiting reviewer`: `last_comment_by_viewer` is already `true` and no new
     reviewer reply arrived since (surface for awareness; default action `Skip`
     unless the user wants to follow up).
4. **Draft fixes and replies**:
   - For `Valid` / `Partially valid`: outline the minimal code fix (files,
     functions, tests to add/update) and draft a concise reply citing
     `<commit-sha>` as a placeholder where the fix commit will go.
   - For `Not valid`: draft a polite, concise, evidence-backed reply explaining
     why no code change is needed.
   - **Resolution plan**:
     - `can_auto_resolve == true` (bot-only thread, including threads where the
       only human replies are from `viewer_login` / `pr_author_login`): plan to
       **Resolve** after replying — both for fixed items and rebutted false
       positives.
     - `can_auto_resolve == false` (human-authored thread, or bot thread where
       another human reviewer joined): plan to **Leave unresolved**.

### 3. Present the proposal and pause for approval

Hard stop before any file edit, git commit/push, or GitHub reply/resolve call.
Present one clear proposal packet:

1. **PR Header**: `#<number>` — title, URL, branch → base, and any dirty-tree or
   `head_matches_local == false` warning.
2. **Summary Table**:

   | # | Kind & Location | Author | Verdict | Action | Resolution |
   |---|-----------------|--------|---------|--------|------------|
   | 1 | `src/foo.py:42` | `cursor[bot]` (bot) | Valid | Fix + Reply | Resolve |
   | 2 | `src/bar.py:18` | `alice` (human) | Not valid | Reply only | Leave unresolved |
   | 3 | Top-level review | `alice` (human) | Needs input | Reply only | Top-level (cannot be resolved) |

3. **Per-Item Details**: For each item, show:
   - Comment summary + link
   - Verification finding (concrete file/symbol/behavior observed)
   - Proposed code fix (if any)
   - Draft reply (verbatim text, using `<commit-sha>` placeholder if fixing)
4. **Approval Prompt**: Ask the user to approve proceeding (apply fixes, run
   checks, commit & push, post replies, resolve bot-only threads), or specify
   any edits, items to skip, or explicit resolution overrides.

### 4. Execute approved changes

Only after explicit user approval:

1. **Apply approved code fixes & verify locally**:
   - Edit only the approved changes.
   - Run the repository's targeted tests, typecheck, and/or linter for the
     touched files. If checks fail, fix or report before committing/pushing.
2. **Commit and push before posting replies**:
   - If any code fixes were applied, stage only the modified files (never `git
     add -A` blindly over unrelated dirty files), commit (e.g. `Address PR
     review comments`), and `git push` the current branch.
   - If `git push` fails, stop and report — do not post replies claiming a fix
     is pushed when it isn't.
   - Record `short_sha=$(git rev-parse --short HEAD)` and replace `<commit-sha>`
     in the approved reply drafts with `$short_sha`.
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
     (Only pass `--resolve --force-resolve` if the user explicitly asked to
     resolve a specific human thread during approval.)
   - For each approved actionable top-level comment:
     ```bash
     python3 <skill_dir>/scripts/pr_comments.py comment \
       --pr "<number>" --body-stdin <<'EOF'
     @<author> <reply or brief quote for context>
     EOF
     ```
4. **Completion summary**: Report the pushed commit SHA (if any) and a final
   table listing each item, posted reply URL, and whether the thread was
   resolved or left unresolved.

## Rules

- Never edit files, commit, push, reply, or resolve threads before presenting the
  proposal and receiving explicit user approval.
- Never resolve human-authored threads or bot threads joined by another human
  reviewer unless the user explicitly overrides that item.
- Always resolve bot-only threads (`can_auto_resolve == true`) after replying,
  even when the bot's concern was not valid.
- Always commit and push code fixes before posting replies so reply SHAs exist
  on the remote PR.
- Never use GitHub MCP, GitKraken MCP, or raw `curl` against `api.github.com`.

## Common mistakes

| Mistake | Fix |
|---------|-----|
| Fetching REST `/pulls/{pr}/comments` without GraphQL | REST omits `isResolved` and thread IDs; always use `scripts/pr_comments.py fetch` |
| Resolving a bot thread after a human reviewer joined | `pr_comments.py` treats human-joined bot threads as `human`; never pass `--force-resolve` unprompted |
| Refusing to resolve a bot thread after replying to it yourself | `classify_thread` excludes `viewer_login` / `pr_author_login`, so your own reply keeps it bot-resolvable |
| Posting `"Fixed in <sha>"` before pushing | Commit and push first, then read `git rev-parse --short HEAD` |
| Passing empty `--cursor=` in GraphQL | `pr_comments.py` omits `None` variables; use the helper instead of ad-hoc `gh api` calls |
