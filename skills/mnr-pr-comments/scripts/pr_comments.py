#!/usr/bin/env python3
"""Helper CLI for fetching, replying to, and selectively resolving PR comments via gh."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SANDBOX_SUBSTRINGS = (
    "keyring",
    "keychain",
    "osstatus",
    "token in keyring",
    "connect tunnel failed",
    "proxyconnect",
    "could not resolve host",
    "no such host",
    "error connecting to api.github.com",
)
SANDBOX_REGEXES = (re.compile(r"(connect|proxyconnect).*(^|[^0-9])403([^0-9]|$)", re.IGNORECASE),)
GH_SANDBOX_HINT = (
    "GH_SANDBOX_BLOCKED: command ran in a sandbox (gh token is NOT invalid). "
    "Load /tux-gh-transport and re-run unsandboxed."
)

KNOWN_BOT_LOGINS = {"copilot-pull-request-reviewer"}
PR_JSON_FIELDS = "number,url,title,headRefName,headRefOid,baseRefName,state,author"

REVIEW_THREADS_QUERY = """
query($owner: String!, $repo: String!, $pr: Int!, $cursor: String) {
  viewer {
    login
  }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $pr) {
      author {
        __typename
        login
      }
      reviewThreads(first: 100, after: $cursor) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          id
          isResolved
          isOutdated
          isCollapsed
          path
          line
          startLine
          originalLine
          originalStartLine
          diffSide
          comments(first: 100) {
            totalCount
            nodes {
              id
              databaseId
              url
              body
              createdAt
              diffHunk
              author {
                __typename
                login
              }
            }
          }
        }
      }
    }
  }
}
"""

ISSUE_COMMENTS_QUERY = """
query($owner: String!, $repo: String!, $pr: Int!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $pr) {
      comments(first: 100, after: $cursor) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          id
          databaseId
          url
          body
          createdAt
          isMinimized
          author {
            __typename
            login
          }
        }
      }
    }
  }
}
"""

REVIEWS_QUERY = """
query($owner: String!, $repo: String!, $pr: Int!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $pr) {
      reviews(first: 100, after: $cursor) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          id
          databaseId
          url
          body
          state
          createdAt
          isMinimized
          author {
            __typename
            login
          }
        }
      }
    }
  }
}
"""

THREAD_AUTHORS_QUERY = """
query($threadId: ID!) {
  viewer {
    login
  }
  node(id: $threadId) {
    ... on PullRequestReviewThread {
      id
      isResolved
      pullRequest {
        author {
          __typename
          login
        }
      }
      comments(first: 100) {
        nodes {
          author {
            __typename
            login
          }
        }
      }
    }
  }
}
"""

ADD_THREAD_REPLY_MUTATION = """
mutation($threadId: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: { pullRequestReviewThreadId: $threadId, body: $body }) {
    comment {
      id
      url
      createdAt
      author {
        __typename
        login
      }
    }
  }
}
"""

RESOLVE_THREAD_MUTATION = """
mutation($threadId: ID!) {
  resolveReviewThread(input: { threadId: $threadId }) {
    thread {
      id
      isResolved
    }
  }
}
"""


class SandboxBlockedError(RuntimeError):
    """Raised when gh fails due to sandbox network/keyring restrictions."""


class GhCommandError(RuntimeError):
    """Raised when gh or git fails outside sandbox restrictions."""


def is_sandbox_failure(text: str) -> bool:
    """Return True if output matches known sandbox credential or network blocks."""
    lowered = (text or "").lower()
    if not lowered:
        return False
    if any(needle in lowered for needle in SANDBOX_SUBSTRINGS):
        return True
    return any(pattern.search(lowered) for pattern in SANDBOX_REGEXES)


def run_gh(args: list[str], input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    """Execute gh CLI and raise SandboxBlockedError on sandbox-shaped failures."""
    proc = subprocess.run(
        ["gh", *args],
        input=input_text,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 and is_sandbox_failure(f"{proc.stderr}\n{proc.stdout}"):
        detail = (proc.stderr or proc.stdout).strip()
        if detail:
            print(f"error: {detail}", file=sys.stderr)
        print(GH_SANDBOX_HINT, file=sys.stderr)
        raise SandboxBlockedError(detail or GH_SANDBOX_HINT)
    return proc


def run_git(args: list[str]) -> str:
    """Execute a git command and return stripped stdout, raising GhCommandError on failure."""
    proc = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise GhCommandError(f"git {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout.strip()


def run_graphql(query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run a GraphQL query/mutation via `gh api graphql`, omitting None variables."""
    cmd = ["api", "graphql", "-f", f"query={query}"]
    for key, val in (variables or {}).items():
        if val is None:
            continue
        if isinstance(val, bool):
            cmd.extend(["-F", f"{key}={'true' if val else 'false'}"])
        elif isinstance(val, int):
            cmd.extend(["-F", f"{key}={val}"])
        else:
            cmd.extend(["-f", f"{key}={val}"])

    proc = run_gh(cmd)
    if proc.returncode != 0:
        raise GhCommandError((proc.stderr or proc.stdout).strip() or "gh api graphql failed")

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GhCommandError(f"Invalid JSON from gh api graphql: {exc}") from exc

    if payload.get("errors"):
        messages = "; ".join(str(err.get("message") or err) for err in payload["errors"])
        raise GhCommandError(f"GraphQL error: {messages}")

    return payload.get("data") or {}


def is_bot_author(author: dict[str, Any] | None) -> bool:
    """Return True if a GitHub author object represents a bot account."""
    if not author:
        return False
    if author.get("__typename") == "Bot":
        return True
    login = (author.get("login") or "").lower()
    if not login:
        return False
    return login.endswith("[bot]") or login in KNOWN_BOT_LOGINS


def _format_author(author: dict[str, Any] | None) -> dict[str, Any]:
    if not author:
        return {"login": "ghost", "typename": "Unknown", "is_bot": False}
    return {
        "login": author.get("login") or "ghost",
        "typename": author.get("__typename") or "User",
        "is_bot": is_bot_author(author),
    }


def classify_thread(
    comments: list[dict[str, Any]],
    viewer_login: str | None,
    pr_author_login: str | None = None,
) -> dict[str, Any]:
    """Classify a review thread as auto-resolvable bot-only or human-retained."""
    if not comments:
        return {
            "classification": "human",
            "can_auto_resolve": False,
            "root_is_bot": False,
            "human_joined_bot_thread": False,
            "other_human_participants": [],
            "last_comment_by_viewer": False,
        }

    exempt = {login.lower() for login in (viewer_login, pr_author_login) if login}
    root_is_bot = is_bot_author(comments[0].get("author"))

    other_human_participants: list[str] = []
    seen_humans: set[str] = set()
    for comment in comments:
        author = comment.get("author")
        if is_bot_author(author):
            continue
        login = (author or {}).get("login") or "ghost"
        lowered = login.lower()
        if lowered in exempt or lowered in seen_humans:
            continue
        seen_humans.add(lowered)
        other_human_participants.append(login)

    can_auto_resolve = root_is_bot and len(other_human_participants) == 0
    human_joined_bot_thread = root_is_bot and len(other_human_participants) > 0
    classification = "bot" if can_auto_resolve else "human"

    last_login = ((comments[-1].get("author") or {}).get("login") or "").lower()
    last_comment_by_viewer = bool(viewer_login and last_login == viewer_login.lower())

    return {
        "classification": classification,
        "can_auto_resolve": can_auto_resolve,
        "root_is_bot": root_is_bot,
        "human_joined_bot_thread": human_joined_bot_thread,
        "other_human_participants": other_human_participants,
        "last_comment_by_viewer": last_comment_by_viewer,
    }


def parse_owner_repo_from_url(url: str) -> tuple[str, str] | None:
    """Extract (owner, repo) from a GitHub pull request URL."""
    if not url:
        return None
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) >= 4 and parts[2] == "pull":
        return parts[0], parts[1]
    return None


def _parse_open_pr_object(raw: str) -> dict[str, Any] | None:
    if not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(data, list):
        data = data[0] if data else None
    if isinstance(data, dict) and isinstance(data.get("number"), int) and data.get("state") == "OPEN":
        return data
    return None


def find_open_pr() -> tuple[dict[str, Any] | None, str, str]:
    """Locate the open PR for the current checkout. Returns (pr_dict_or_None, branch, head_sha)."""
    head_sha = run_git(["rev-parse", "HEAD"])
    branch_proc = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True, check=False)
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""

    # 1. gh pr view (current branch association)
    proc = run_gh(["pr", "view", "--json", PR_JSON_FIELDS])
    if proc.returncode == 0:
        pr = _parse_open_pr_object(proc.stdout)
        if pr:
            return {"method": "pr_view", **pr}, branch, head_sha

    # 2. gh pr list --head <branch>
    if branch:
        proc = run_gh(["pr", "list", "--head", branch, "--state", "open", "--limit", "1", "--json", PR_JSON_FIELDS])
        if proc.returncode != 0:
            raise GhCommandError((proc.stderr or proc.stdout).strip() or "gh pr list failed")
        pr = _parse_open_pr_object(proc.stdout)
        if pr:
            return {"method": "pr_list_head", **pr}, branch, head_sha

    # 3. Detached HEAD: match open PR by headRefOid
    if not branch:
        proc = run_gh(["pr", "list", "--state", "open", "--limit", "100", "--json", PR_JSON_FIELDS])
        if proc.returncode != 0:
            raise GhCommandError((proc.stderr or proc.stdout).strip() or "gh pr list failed")
        try:
            prs = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError:
            prs = []
        for item in prs:
            if isinstance(item, dict) and item.get("headRefOid") == head_sha and item.get("state") == "OPEN":
                return {"method": "pr_list_sha", **item}, branch, head_sha

    # 4. gh pr view <branch> by explicit branch name
    if branch:
        proc = run_gh(["pr", "view", branch, "--json", PR_JSON_FIELDS])
        if proc.returncode == 0:
            pr = _parse_open_pr_object(proc.stdout)
            if pr:
                return {"method": "pr_view_branch", **pr}, branch, head_sha

    return None, branch, head_sha


def _resolve_owner_repo(pr_url: str) -> tuple[str, str]:
    parsed = parse_owner_repo_from_url(pr_url)
    if parsed:
        return parsed
    proc = run_gh(["repo", "view", "--json", "nameWithOwner"])
    if proc.returncode != 0:
        raise GhCommandError((proc.stderr or proc.stdout).strip() or "gh repo view failed")
    data = json.loads(proc.stdout)
    owner_repo = data.get("nameWithOwner", "")
    if "/" not in owner_repo:
        raise GhCommandError(f"Could not determine owner/repo from {pr_url!r} or {owner_repo!r}")
    owner, repo = owner_repo.split("/", 1)
    return owner, repo


def _paginate_review_threads(
    owner: str, repo: str, pr_number: int
) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    viewer_login: str | None = None
    pr_author_login: str | None = None
    threads: list[dict[str, Any]] = []
    cursor: str | None = None

    while True:
        data = run_graphql(
            REVIEW_THREADS_QUERY,
            {"owner": owner, "repo": repo, "pr": pr_number, "cursor": cursor},
        )
        if viewer_login is None:
            viewer_login = (data.get("viewer") or {}).get("login")
        pr_node = (data.get("repository") or {}).get("pullRequest") or {}
        if pr_author_login is None:
            pr_author_login = (pr_node.get("author") or {}).get("login")
        conn = pr_node.get("reviewThreads") or {}
        threads.extend(conn.get("nodes") or [])
        page_info = conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
        if not cursor:
            break

    return viewer_login, pr_author_login, threads


def _paginate_pr_connection(query: str, owner: str, repo: str, pr_number: int, field: str) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        data = run_graphql(query, {"owner": owner, "repo": repo, "pr": pr_number, "cursor": cursor})
        pr_node = (data.get("repository") or {}).get("pullRequest") or {}
        conn = pr_node.get(field) or {}
        nodes.extend(conn.get("nodes") or [])
        page_info = conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
        if not cursor:
            break
    return nodes


def _simplify_comment(node: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": node.get("id"),
        "databaseId": node.get("databaseId"),
        "url": node.get("url"),
        "body": node.get("body") or "",
        "createdAt": node.get("createdAt"),
        "author": _format_author(node.get("author")),
    }


def cmd_fetch(_args: argparse.Namespace) -> int:
    """Fetch open PR metadata, unresolved review threads, and top-level comments."""
    pr, local_branch, local_head_sha = find_open_pr()
    if pr is None:
        print(
            json.dumps(
                {
                    "found": False,
                    "local_branch": local_branch,
                    "local_head_sha": local_head_sha,
                },
                indent=2,
            )
        )
        return 1

    owner, repo = _resolve_owner_repo(pr.get("url", ""))
    pr_number = pr["number"]
    viewer_login, pr_author_login, raw_threads = _paginate_review_threads(owner, repo, pr_number)
    raw_issue_comments = _paginate_pr_connection(ISSUE_COMMENTS_QUERY, owner, repo, pr_number, "comments")
    raw_reviews = _paginate_pr_connection(REVIEWS_QUERY, owner, repo, pr_number, "reviews")

    unresolved_threads: list[dict[str, Any]] = []
    for thread in raw_threads:
        if thread.get("isResolved"):
            continue
        comments_conn = thread.get("comments") or {}
        comment_nodes = comments_conn.get("nodes") or []
        total_count = comments_conn.get("totalCount") or len(comment_nodes)
        cls = classify_thread(comment_nodes, viewer_login, pr_author_login)
        diff_hunk = comment_nodes[0].get("diffHunk") if comment_nodes else None
        unresolved_threads.append(
            {
                "id": thread.get("id"),
                "isOutdated": bool(thread.get("isOutdated")),
                "isCollapsed": bool(thread.get("isCollapsed")),
                "path": thread.get("path"),
                "line": thread.get("line"),
                "startLine": thread.get("startLine"),
                "originalLine": thread.get("originalLine"),
                "originalStartLine": thread.get("originalStartLine"),
                "diffSide": thread.get("diffSide"),
                "diff_hunk": diff_hunk,
                "comments_truncated": total_count > len(comment_nodes),
                "comments": [_simplify_comment(c) for c in comment_nodes],
                **cls,
            }
        )

    top_level_comments: list[dict[str, Any]] = []
    viewer_lower = viewer_login.lower() if viewer_login else None
    pr_author_lower = pr_author_login.lower() if pr_author_login else None

    for item in raw_issue_comments:
        if item.get("isMinimized"):
            continue
        simplified = _simplify_comment(item)
        login_lower = simplified["author"]["login"].lower()
        top_level_comments.append(
            {
                "kind": "issue_comment",
                "state": None,
                **simplified,
                "authored_by_viewer": bool(viewer_lower and login_lower == viewer_lower),
                "authored_by_pr_author": bool(pr_author_lower and login_lower == pr_author_lower),
            }
        )

    for review in raw_reviews:
        if review.get("isMinimized"):
            continue
        if not (review.get("body") or "").strip():
            continue
        simplified = _simplify_comment(review)
        login_lower = simplified["author"]["login"].lower()
        top_level_comments.append(
            {
                "kind": "review_body",
                "state": review.get("state"),
                **simplified,
                "authored_by_viewer": bool(viewer_lower and login_lower == viewer_lower),
                "authored_by_pr_author": bool(pr_author_lower and login_lower == pr_author_lower),
            }
        )

    top_level_comments.sort(key=lambda c: c.get("createdAt") or "")

    bot_threads = sum(1 for t in unresolved_threads if t["classification"] == "bot")
    human_threads = len(unresolved_threads) - bot_threads

    output = {
        "found": True,
        "viewer_login": viewer_login,
        "owner": owner,
        "repo": repo,
        "pr": pr,
        "local_branch": local_branch,
        "local_head_sha": local_head_sha,
        "head_matches_local": pr.get("headRefOid") == local_head_sha,
        "review_threads": unresolved_threads,
        "top_level_comments": top_level_comments,
        "counts": {
            "review_threads": len(unresolved_threads),
            "bot_threads": bot_threads,
            "human_threads": human_threads,
            "top_level_comments": len(top_level_comments),
        },
    }
    print(json.dumps(output, indent=2))
    return 0


def _read_body_arg(args: argparse.Namespace) -> str:
    if args.body is not None:
        return args.body
    if args.body_file is not None:
        return Path(args.body_file).read_text(encoding="utf-8")
    return sys.stdin.read()


def _check_thread_auto_resolve(thread_id: str) -> tuple[bool, str | None]:
    data = run_graphql(THREAD_AUTHORS_QUERY, {"threadId": thread_id})
    viewer_login = (data.get("viewer") or {}).get("login")
    node = data.get("node")
    if not node:
        raise GhCommandError(f"Review thread not found: {thread_id}")
    pr_author_login = ((node.get("pullRequest") or {}).get("author") or {}).get("login")
    comments = (node.get("comments") or {}).get("nodes") or []
    cls = classify_thread(comments, viewer_login, pr_author_login)
    if cls["can_auto_resolve"]:
        return True, None
    if cls["human_joined_bot_thread"]:
        joined = ", ".join(cls["other_human_participants"])
        return False, f"Refusing to auto-resolve bot thread joined by human reviewer(s): {joined}"
    return False, "Refusing to auto-resolve human-authored review thread"


def cmd_reply(args: argparse.Namespace) -> int:
    """Post a reply to a review thread and optionally resolve bot-only threads."""
    body = _read_body_arg(args)
    if not body.strip():
        raise GhCommandError("Reply body cannot be empty")

    reply_data = run_graphql(ADD_THREAD_REPLY_MUTATION, {"threadId": args.thread_id, "body": body})
    comment_node = (reply_data.get("addPullRequestReviewThreadReply") or {}).get("comment") or {}
    reply_url = comment_node.get("url")

    if not args.resolve:
        print(json.dumps({"replied": True, "reply_url": reply_url, "resolved": False}, indent=2))
        return 0

    if not args.force_resolve:
        allowed, reason = _check_thread_auto_resolve(args.thread_id)
        if not allowed:
            print(
                json.dumps(
                    {
                        "replied": True,
                        "reply_url": reply_url,
                        "resolved": False,
                        "refusal_reason": reason,
                    },
                    indent=2,
                )
            )
            return 3

    run_graphql(RESOLVE_THREAD_MUTATION, {"threadId": args.thread_id})
    print(json.dumps({"replied": True, "reply_url": reply_url, "resolved": True}, indent=2))
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    """Resolve a review thread after verifying it is bot-only (unless --force-resolve)."""
    if not args.force_resolve:
        allowed, reason = _check_thread_auto_resolve(args.thread_id)
        if not allowed:
            print(
                json.dumps(
                    {
                        "thread_id": args.thread_id,
                        "resolved": False,
                        "refusal_reason": reason,
                    },
                    indent=2,
                )
            )
            return 3

    run_graphql(RESOLVE_THREAD_MUTATION, {"threadId": args.thread_id})
    print(json.dumps({"thread_id": args.thread_id, "resolved": True}, indent=2))
    return 0


def cmd_comment(args: argparse.Namespace) -> int:
    """Post a top-level comment on a PR."""
    body = _read_body_arg(args)
    if not body.strip():
        raise GhCommandError("Comment body cannot be empty")

    proc = run_gh(["pr", "comment", str(args.pr), "--body-file", "-"], input_text=body)
    if proc.returncode != 0:
        raise GhCommandError((proc.stderr or proc.stdout).strip() or "gh pr comment failed")
    print(json.dumps({"pr": args.pr, "commented": True, "url": proc.stdout.strip()}, indent=2))
    return 0


def _add_body_group(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--body", help="Comment body text")
    group.add_argument("--body-file", help="Path to file containing comment body")
    group.add_argument("--body-stdin", action="store_true", help="Read comment body from stdin")


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser."""
    parser = argparse.ArgumentParser(description="Manage open PR review comments via gh CLI.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    fetch_p = subparsers.add_parser("fetch", help="Fetch current branch open PR and unresolved comments.")
    fetch_p.set_defaults(func=cmd_fetch)

    reply_p = subparsers.add_parser("reply", help="Reply to an inline PR review thread.")
    reply_p.add_argument("--thread-id", required=True, help="GraphQL PullRequestReviewThread ID (PRRT_...)")
    _add_body_group(reply_p)
    reply_p.add_argument("--resolve", action="store_true", help="Resolve the thread after replying (bot-only guard)")
    reply_p.add_argument(
        "--force-resolve",
        action="store_true",
        help="Bypass the bot-only resolution guard (only when user explicitly requested)",
    )
    reply_p.set_defaults(func=cmd_reply)

    resolve_p = subparsers.add_parser("resolve", help="Resolve an inline PR review thread.")
    resolve_p.add_argument("--thread-id", required=True, help="GraphQL PullRequestReviewThread ID (PRRT_...)")
    resolve_p.add_argument(
        "--force-resolve",
        action="store_true",
        help="Bypass the bot-only resolution guard (only when user explicitly requested)",
    )
    resolve_p.set_defaults(func=cmd_resolve)

    comment_p = subparsers.add_parser("comment", help="Post a top-level PR comment.")
    comment_p.add_argument("--pr", required=True, type=int, help="Pull request number")
    _add_body_group(comment_p)
    comment_p.set_defaults(func=cmd_comment)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except SandboxBlockedError:
        return 2
    except GhCommandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
