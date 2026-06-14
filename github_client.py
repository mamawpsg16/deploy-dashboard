"""Thin PyGithub wrappers for the promotion dashboard."""
from __future__ import annotations

from dataclasses import dataclass

from github import Github, GithubException


# Conclusions that mean a check run finished badly.
BAD_CONCLUSIONS = {"failure", "cancelled", "timed_out", "action_required", "stale"}


@dataclass
class ChecksResult:
    state: str            # "success" | "pending" | "failure" | "none"
    total: int
    passed: int
    failed: int
    pending: int
    details: list[tuple[str, str]]   # (check name, status/conclusion)


def get_client(token: str) -> Github:
    return Github(token, per_page=100)


def get_repo(token: str, full_name: str):
    return get_client(token).get_repo(full_name)


def list_branches(repo) -> list[str]:
    return [b.name for b in repo.get_branches()]


def feature_branches(repo, protected: set[str]) -> list[str]:
    return [b for b in list_branches(repo) if b not in protected]


def head_sha(repo, branch: str) -> str:
    return repo.get_branch(branch).commit.sha


def checks_for_sha(repo, sha: str) -> ChecksResult:
    """Combine GitHub check runs + the legacy commit status API into one verdict."""
    commit = repo.get_commit(sha)

    details: list[tuple[str, str]] = []
    passed = failed = pending = 0

    # Modern check runs (GitHub Actions reports here).
    for run in commit.get_check_runs():
        if run.status != "completed":
            pending += 1
            details.append((run.name, run.status))
        elif run.conclusion in BAD_CONCLUSIONS:
            failed += 1
            details.append((run.name, run.conclusion))
        else:  # success, neutral, skipped
            passed += 1
            details.append((run.name, run.conclusion))

    # Legacy commit statuses (some integrations still use these).
    combined = commit.get_combined_status()
    for st in combined.statuses:
        label = st.context
        if st.state == "pending":
            pending += 1
        elif st.state == "success":
            passed += 1
        else:
            failed += 1
        details.append((label, st.state))

    total = passed + failed + pending
    if total == 0:
        state = "none"
    elif failed > 0:
        state = "failure"
    elif pending > 0:
        state = "pending"
    else:
        state = "success"

    return ChecksResult(state, total, passed, failed, pending, details)


def branch_checks(repo, branch: str) -> ChecksResult:
    return checks_for_sha(repo, head_sha(repo, branch))


def get_open_pr(repo, base: str, head: str):
    owner = repo.owner.login
    pulls = repo.get_pulls(state="open", base=base, head=f"{owner}:{head}")
    for pr in pulls:
        return pr
    return None


def list_open_prs(repo) -> list[dict]:
    """Open PRs as lightweight rows for the picker."""
    return [
        {"number": pr.number, "head": pr.head.ref, "base": pr.base.ref,
         "title": pr.title, "pr": pr}
        for pr in repo.get_pulls(state="open")
    ]


def create_or_get_pr(repo, base: str, head: str, title: str, body: str = ""):
    existing = get_open_pr(repo, base, head)
    if existing:
        return existing, False
    pr = repo.create_pull(base=base, head=head, title=title, body=body)
    return pr, True


def branches_identical(repo, base: str, head: str) -> bool:
    """True when head has nothing to promote into base."""
    cmp = repo.compare(base, head)
    return cmp.ahead_by == 0


def commits_ahead(repo, base: str, head: str) -> int:
    """How many commits `head` is ahead of `base` (0 if base missing/identical)."""
    try:
        return repo.compare(base, head).ahead_by
    except GithubException:
        return 0


def merge_pr(repo, pr, method: str = "merge") -> bool:
    pr.update()
    if pr.merged:
        return True
    if not pr.mergeable:
        raise GithubException(409, {"message": "PR is not mergeable (conflicts?)"}, None)
    result = pr.merge(merge_method=method)
    return result.merged
