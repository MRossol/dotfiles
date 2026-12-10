#!/usr/bin/env python3
"""Unit tests for pr_comments.py (network-free via subprocess/gh mocks)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pr_comments  # noqa: E402


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["gh"], returncode=returncode, stdout=stdout, stderr=stderr)


class BotAndThreadClassificationTests(unittest.TestCase):
    def test_is_bot_author(self) -> None:
        self.assertTrue(pr_comments.is_bot_author({"__typename": "Bot", "login": "cursor"}))
        self.assertTrue(pr_comments.is_bot_author({"__typename": "User", "login": "dependabot[bot]"}))
        self.assertTrue(pr_comments.is_bot_author({"__typename": "User", "login": "Copilot-Pull-Request-Reviewer"}))
        self.assertFalse(pr_comments.is_bot_author({"__typename": "User", "login": "alice"}))
        self.assertFalse(pr_comments.is_bot_author(None))

    def test_classify_bot_only_thread(self) -> None:
        comments = [{"author": {"__typename": "Bot", "login": "cursor[bot]"}}]
        res = pr_comments.classify_thread(comments, viewer_login="mrossol", pr_author_login="mrossol")
        self.assertEqual(res["classification"], "bot")
        self.assertTrue(res["can_auto_resolve"])
        self.assertTrue(res["root_is_bot"])
        self.assertFalse(res["human_joined_bot_thread"])
        self.assertEqual(res["other_human_participants"], [])
        self.assertFalse(res["last_comment_by_viewer"])

    def test_classify_bot_thread_with_viewer_reply_remains_auto_resolvable(self) -> None:
        comments = [
            {"author": {"__typename": "Bot", "login": "coderabbitai[bot]"}},
            {"author": {"__typename": "User", "login": "mrossol"}},
        ]
        res = pr_comments.classify_thread(comments, viewer_login="MROSSOL", pr_author_login="mrossol")
        self.assertEqual(res["classification"], "bot")
        self.assertTrue(res["can_auto_resolve"])
        self.assertFalse(res["human_joined_bot_thread"])
        self.assertTrue(res["last_comment_by_viewer"])

    def test_classify_bot_thread_joined_by_other_human_reviewer(self) -> None:
        comments = [
            {"author": {"__typename": "Bot", "login": "cursor[bot]"}},
            {"author": {"__typename": "User", "login": "mrossol"}},
            {"author": {"__typename": "User", "login": "reviewer-bob"}},
        ]
        res = pr_comments.classify_thread(comments, viewer_login="mrossol", pr_author_login="mrossol")
        self.assertEqual(res["classification"], "human")
        self.assertFalse(res["can_auto_resolve"])
        self.assertTrue(res["root_is_bot"])
        self.assertTrue(res["human_joined_bot_thread"])
        self.assertEqual(res["other_human_participants"], ["reviewer-bob"])
        self.assertFalse(res["last_comment_by_viewer"])

    def test_classify_human_root_with_bot_reply(self) -> None:
        comments = [
            {"author": {"__typename": "User", "login": "reviewer-bob"}},
            {"author": {"__typename": "Bot", "login": "copilot-pull-request-reviewer"}},
        ]
        res = pr_comments.classify_thread(comments, viewer_login="mrossol", pr_author_login="mrossol")
        self.assertEqual(res["classification"], "human")
        self.assertFalse(res["can_auto_resolve"])
        self.assertFalse(res["root_is_bot"])
        self.assertFalse(res["human_joined_bot_thread"])
        self.assertEqual(res["other_human_participants"], ["reviewer-bob"])

    def test_classify_pr_author_self_review_root_kept_human(self) -> None:
        comments = [{"author": {"__typename": "User", "login": "mrossol"}}]
        res = pr_comments.classify_thread(comments, viewer_login="mrossol", pr_author_login="mrossol")
        self.assertEqual(res["classification"], "human")
        self.assertFalse(res["can_auto_resolve"])
        self.assertFalse(res["root_is_bot"])
        self.assertTrue(res["last_comment_by_viewer"])


class SandboxAndUrlTests(unittest.TestCase):
    def test_is_sandbox_failure_true_positives(self) -> None:
        self.assertTrue(pr_comments.is_sandbox_failure("Failed to log in to github.com account (keyring)"))
        self.assertTrue(pr_comments.is_sandbox_failure("proxyconnect tcp: CONNECT tunnel failed, response 403"))
        self.assertTrue(pr_comments.is_sandbox_failure("Could not resolve host: api.github.com"))
        self.assertTrue(pr_comments.is_sandbox_failure("error connecting to api.github.com"))

    def test_is_sandbox_failure_false_positives(self) -> None:
        self.assertFalse(pr_comments.is_sandbox_failure("HTTP 401: Bad credentials"))
        self.assertFalse(pr_comments.is_sandbox_failure("HTTP 403: Resource not accessible by integration"))
        self.assertFalse(pr_comments.is_sandbox_failure("PR #403 has no open review comments"))
        self.assertFalse(pr_comments.is_sandbox_failure(""))

    def test_parse_owner_repo_from_url(self) -> None:
        self.assertEqual(
            pr_comments.parse_owner_repo_from_url("https://github.com/crossnokaye/my-repo/pull/42"),
            ("crossnokaye", "my-repo"),
        )
        self.assertEqual(
            pr_comments.parse_owner_repo_from_url("https://ghe.example.com/org/proj/pull/99/files"),
            ("org", "proj"),
        )
        self.assertIsNone(pr_comments.parse_owner_repo_from_url("https://github.com/org/proj/issues/12"))
        self.assertIsNone(pr_comments.parse_owner_repo_from_url(""))


class FetchCommandTests(unittest.TestCase):
    def test_fetch_pagination_and_filtering(self) -> None:
        pr_info = (
            {
                "method": "pr_view",
                "number": 77,
                "url": "https://github.com/acme/widget/pull/77",
                "title": "Fix widget",
                "headRefName": "feat/widget",
                "headRefOid": "abc123def456",
                "baseRefName": "main",
                "state": "OPEN",
                "author": {"login": "mrossol"},
            },
            "feat/widget",
            "abc123def456",
        )

        page1_threads = {
            "viewer": {"login": "mrossol"},
            "repository": {
                "pullRequest": {
                    "author": {"__typename": "User", "login": "mrossol"},
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": True, "endCursor": "CUR1"},
                        "nodes": [
                            {
                                "id": "PRRT_resolved",
                                "isResolved": True,
                                "isOutdated": False,
                                "isCollapsed": False,
                                "path": "a.py",
                                "line": 10,
                                "startLine": None,
                                "originalLine": 10,
                                "originalStartLine": None,
                                "diffSide": "RIGHT",
                                "comments": {"totalCount": 1, "nodes": []},
                            },
                            {
                                "id": "PRRT_bot",
                                "isResolved": False,
                                "isOutdated": False,
                                "isCollapsed": False,
                                "path": "b.py",
                                "line": 22,
                                "startLine": 20,
                                "originalLine": 22,
                                "originalStartLine": 20,
                                "diffSide": "RIGHT",
                                "comments": {
                                    "totalCount": 1,
                                    "nodes": [
                                        {
                                            "id": "C1",
                                            "databaseId": 101,
                                            "url": "https://github.com/acme/widget/pull/77#discussion_r101",
                                            "body": "Null check needed",
                                            "createdAt": "2026-12-10T10:00:00Z",
                                            "diffHunk": "@@ -20,3 +20,3 @@",
                                            "author": {"__typename": "Bot", "login": "cursor[bot]"},
                                        }
                                    ],
                                },
                            },
                        ],
                    },
                }
            },
        }
        page2_threads = {
            "viewer": {"login": "mrossol"},
            "repository": {
                "pullRequest": {
                    "author": {"__typename": "User", "login": "mrossol"},
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "id": "PRRT_human",
                                "isResolved": False,
                                "isOutdated": False,
                                "isCollapsed": False,
                                "path": "c.py",
                                "line": 5,
                                "startLine": None,
                                "originalLine": 5,
                                "originalStartLine": None,
                                "diffSide": "RIGHT",
                                "comments": {
                                    "totalCount": 1,
                                    "nodes": [
                                        {
                                            "id": "C2",
                                            "databaseId": 102,
                                            "url": "https://github.com/acme/widget/pull/77#discussion_r102",
                                            "body": "Rename helper?",
                                            "createdAt": "2026-12-10T10:05:00Z",
                                            "diffHunk": "@@ -1,3 +1,3 @@",
                                            "author": {"__typename": "User", "login": "alice"},
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                }
            },
        }
        issue_comments_page = {
            "repository": {
                "pullRequest": {
                    "comments": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "id": "IC1",
                                "databaseId": 201,
                                "url": "https://github.com/acme/widget/pull/77#issuecomment-201",
                                "body": "Outdated deploy comment",
                                "createdAt": "2026-12-10T09:00:00Z",
                                "isMinimized": True,
                                "author": {"__typename": "Bot", "login": "vercel[bot]"},
                            },
                            {
                                "id": "IC2",
                                "databaseId": 202,
                                "url": "https://github.com/acme/widget/pull/77#issuecomment-202",
                                "body": "Please add migration notes to the PR description.",
                                "createdAt": "2026-12-10T10:10:00Z",
                                "isMinimized": False,
                                "author": {"__typename": "User", "login": "alice"},
                            },
                        ],
                    }
                }
            }
        }
        reviews_page = {
            "repository": {
                "pullRequest": {
                    "reviews": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "id": "R1",
                                "databaseId": 301,
                                "url": "https://github.com/acme/widget/pull/77#pullrequestreview-301",
                                "body": "   ",
                                "state": "COMMENTED",
                                "createdAt": "2026-12-10T09:30:00Z",
                                "isMinimized": False,
                                "author": {"__typename": "User", "login": "alice"},
                            },
                            {
                                "id": "R2",
                                "databaseId": 302,
                                "url": "https://github.com/acme/widget/pull/77#pullrequestreview-302",
                                "body": "Overall architecture looks solid; please address the two inline items.",
                                "state": "CHANGES_REQUESTED",
                                "createdAt": "2026-12-10T10:06:00Z",
                                "isMinimized": False,
                                "author": {"__typename": "User", "login": "alice"},
                            },
                        ],
                    }
                }
            }
        }

        stdout_buf = io.StringIO()
        with (
            patch.object(pr_comments, "find_open_pr", return_value=pr_info),
            patch.object(
                pr_comments,
                "run_graphql",
                side_effect=[page1_threads, page2_threads, issue_comments_page, reviews_page],
            ) as mock_gql,
            redirect_stdout(stdout_buf),
        ):
            rc = pr_comments.main(["fetch"])

        self.assertEqual(rc, 0)
        self.assertEqual(mock_gql.call_count, 4)
        self.assertIsNone(mock_gql.call_args_list[0].args[1]["cursor"])
        self.assertEqual(mock_gql.call_args_list[1].args[1]["cursor"], "CUR1")

        result = json.loads(stdout_buf.getvalue())
        self.assertTrue(result["found"])
        self.assertTrue(result["head_matches_local"])
        self.assertEqual(result["counts"]["review_threads"], 2)
        self.assertEqual(result["counts"]["bot_threads"], 1)
        self.assertEqual(result["counts"]["human_threads"], 1)
        self.assertEqual(result["counts"]["top_level_comments"], 2)
        self.assertEqual([t["id"] for t in result["review_threads"]], ["PRRT_bot", "PRRT_human"])
        self.assertEqual([c["id"] for c in result["top_level_comments"]], ["R2", "IC2"])

    def test_fetch_no_open_pr_exits_1(self) -> None:
        stdout_buf = io.StringIO()
        with (
            patch.object(pr_comments, "find_open_pr", return_value=(None, "feat/none", "deadbeef")),
            redirect_stdout(stdout_buf),
        ):
            rc = pr_comments.main(["fetch"])

        self.assertEqual(rc, 1)
        payload = json.loads(stdout_buf.getvalue())
        self.assertFalse(payload["found"])
        self.assertEqual(payload["local_branch"], "feat/none")

    def test_fetch_sandbox_blocked_exits_2(self) -> None:
        stderr_buf = io.StringIO()
        with (
            patch("subprocess.run") as mock_sub,
            redirect_stderr(stderr_buf),
        ):
            mock_sub.side_effect = [
                _completed(0, stdout="deadbeef\n"),
                _completed(0, stdout="feat/x\n"),
                _completed(1, stderr="Failed to log in to github.com account (keyring)"),
            ]
            rc = pr_comments.main(["fetch"])

        self.assertEqual(rc, 2)
        self.assertIn("GH_SANDBOX_BLOCKED", stderr_buf.getvalue())


class ReplyAndResolveTests(unittest.TestCase):
    def test_reply_and_resolve_bot_thread_after_viewer_reply(self) -> None:
        reply_resp = {
            "addPullRequestReviewThreadReply": {
                "comment": {"id": "C99", "url": "https://github.com/acme/widget/pull/77#discussion_r99"}
            }
        }
        authors_resp = {
            "viewer": {"login": "mrossol"},
            "node": {
                "id": "PRRT_bot",
                "isResolved": False,
                "pullRequest": {"author": {"__typename": "User", "login": "mrossol"}},
                "comments": {
                    "nodes": [
                        {"author": {"__typename": "Bot", "login": "cursor[bot]"}},
                        {"author": {"__typename": "User", "login": "mrossol"}},
                    ]
                },
            },
        }
        resolve_resp = {"resolveReviewThread": {"thread": {"id": "PRRT_bot", "isResolved": True}}}

        stdout_buf = io.StringIO()
        with (
            patch.object(
                pr_comments,
                "run_graphql",
                side_effect=[reply_resp, authors_resp, resolve_resp],
            ) as mock_gql,
            redirect_stdout(stdout_buf),
        ):
            rc = pr_comments.main(["reply", "--thread-id", "PRRT_bot", "--body", "Fixed in abc1234.", "--resolve"])

        self.assertEqual(rc, 0)
        self.assertEqual(mock_gql.call_count, 3)
        payload = json.loads(stdout_buf.getvalue())
        self.assertTrue(payload["replied"])
        self.assertTrue(payload["resolved"])

    def test_reply_resolve_refuses_human_thread(self) -> None:
        reply_resp = {
            "addPullRequestReviewThreadReply": {
                "comment": {"id": "C100", "url": "https://github.com/acme/widget/pull/77#discussion_r100"}
            }
        }
        authors_resp = {
            "viewer": {"login": "mrossol"},
            "node": {
                "id": "PRRT_human",
                "isResolved": False,
                "pullRequest": {"author": {"__typename": "User", "login": "mrossol"}},
                "comments": {
                    "nodes": [
                        {"author": {"__typename": "User", "login": "alice"}},
                        {"author": {"__typename": "User", "login": "mrossol"}},
                    ]
                },
            },
        }

        stdout_buf = io.StringIO()
        with (
            patch.object(
                pr_comments,
                "run_graphql",
                side_effect=[reply_resp, authors_resp],
            ) as mock_gql,
            redirect_stdout(stdout_buf),
        ):
            rc = pr_comments.main(["reply", "--thread-id", "PRRT_human", "--body", "Updated.", "--resolve"])

        self.assertEqual(rc, 3)
        self.assertEqual(mock_gql.call_count, 2)
        payload = json.loads(stdout_buf.getvalue())
        self.assertTrue(payload["replied"])
        self.assertFalse(payload["resolved"])
        self.assertIn("human", payload["refusal_reason"].lower())

    def test_resolve_refuses_human_joined_bot_thread_unless_forced(self) -> None:
        authors_resp = {
            "viewer": {"login": "mrossol"},
            "node": {
                "id": "PRRT_mixed",
                "isResolved": False,
                "pullRequest": {"author": {"__typename": "User", "login": "mrossol"}},
                "comments": {
                    "nodes": [
                        {"author": {"__typename": "Bot", "login": "cursor[bot]"}},
                        {"author": {"__typename": "User", "login": "alice"}},
                    ]
                },
            },
        }
        resolve_resp = {"resolveReviewThread": {"thread": {"id": "PRRT_mixed", "isResolved": True}}}

        stdout_buf = io.StringIO()
        with (
            patch.object(pr_comments, "run_graphql", return_value=authors_resp) as mock_gql,
            redirect_stdout(stdout_buf),
        ):
            rc = pr_comments.main(["resolve", "--thread-id", "PRRT_mixed"])

        self.assertEqual(rc, 3)
        self.assertEqual(mock_gql.call_count, 1)
        self.assertIn("alice", json.loads(stdout_buf.getvalue())["refusal_reason"])

        stdout_buf = io.StringIO()
        with (
            patch.object(pr_comments, "run_graphql", return_value=resolve_resp) as mock_gql,
            redirect_stdout(stdout_buf),
        ):
            rc = pr_comments.main(["resolve", "--thread-id", "PRRT_mixed", "--force-resolve"])

        self.assertEqual(rc, 0)
        self.assertEqual(mock_gql.call_count, 1)
        self.assertTrue(json.loads(stdout_buf.getvalue())["resolved"])


if __name__ == "__main__":
    unittest.main()
