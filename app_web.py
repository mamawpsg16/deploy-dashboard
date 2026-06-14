"""Flask backend for the Deploy Pipeline dashboard (design-faithful UI).

Serves the redesigned single-page UI and exposes JSON endpoints backed by the
existing PyGithub helpers in `github_client.py`. The promotion flow walks the
feature → development → uat → main chain up to a chosen target, honouring manual
gates, using a check-state snapshot (no long polling — the UI can refresh).
"""
from __future__ import annotations

import os

from flask import Flask, jsonify, render_template, request
from github import GithubException

import github_client as gh

try:  # load .env for local runs (Docker uses compose env_file)
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

app = Flask(__name__)

# Pipeline chain, ordered. The first hop's head is the chosen PR's branch.
CHAIN = ["development", "uat", "main"]

# Server-side config, seeded from env, overridable via the Settings drawer.
CONFIG = {
    "platform": "github",                       # "github" | "gitlab" (label only)
    "repo": os.getenv("GITHUB_REPO", "mamawpsg16/portfolio"),
    "token": os.getenv("GITHUB_TOKEN", ""),
    "merge_method": "merge",
    "checks_timeout": 900,
    "poll_interval": 15,
    "grace": 60,
}


def _repo():
    """Live PyGithub repo from current config, or raise a clear error."""
    if not CONFIG["token"]:
        raise RuntimeError("No GitHub token set. Open Settings and add one.")
    return gh.get_repo(CONFIG["token"], CONFIG["repo"])


def _badge(state: str) -> tuple[str, str]:
    """Map a checks state to (label, css-class) for the branch card badge."""
    return {
        "success": ("Passing", "pass"),
        "failure": ("Failing", "fail"),
        "pending": ("Checking", "warn"),
        "none": ("No checks", "warn"),
    }.get(state, ("Unknown", "warn"))


@app.route("/")
def index():
    return render_template("index.html")


@app.get("/api/config")
def api_config():
    """Public config — never leaks the token value, only whether one is set."""
    safe = {k: v for k, v in CONFIG.items() if k != "token"}
    safe["hasToken"] = bool(CONFIG["token"])
    return jsonify(safe)


@app.post("/api/settings")
def api_settings():
    data = request.get_json(force=True) or {}
    for key in ("platform", "repo", "merge_method"):
        if data.get(key):
            CONFIG[key] = data[key]
    for key in ("checks_timeout", "poll_interval", "grace"):
        if data.get(key) is not None:
            try:
                CONFIG[key] = int(data[key])
            except (TypeError, ValueError):
                pass
    # Only overwrite the token when a non-empty new value is supplied.
    if data.get("token"):
        CONFIG["token"] = data["token"].strip()
    return api_config()


@app.get("/api/branches")
def api_branches():
    """Health of each protected branch + commits ahead of the next stage."""
    try:
        repo = _repo()
    except (RuntimeError, GithubException) as e:
        return jsonify({"error": str(e)}), 400

    out = []
    for i, br in enumerate(CHAIN):
        row = {"name": br}
        try:
            res = gh.branch_checks(repo, br)
            label, cls = _badge(res.state)
            # ahead of the next protected stage (what's pending to ship down)
            ahead = gh.commits_ahead(repo, CHAIN[i + 1], br) if i + 1 < len(CHAIN) else 0
            row.update(state=res.state, badge=label, badgeClass=cls,
                       passed=res.passed, failed=res.failed, pending=res.pending,
                       ahead=ahead, missing=False)
        except GithubException:
            row.update(state="none", badge="Missing", badgeClass="warn",
                       passed=0, failed=0, pending=0, ahead=0, missing=True)
        out.append(row)
    return jsonify(out)


@app.get("/api/prs")
def api_prs():
    try:
        repo = _repo()
        prs = [{k: p[k] for k in ("number", "head", "base", "title")}
               for p in gh.list_open_prs(repo)]
        return jsonify(prs)
    except (RuntimeError, GithubException) as e:
        return jsonify({"error": str(e)}), 400


def _chain_from(base: str, target: str) -> list[str]:
    """Protected bases from `base` down to `target` inclusive (empty if invalid)."""
    if base not in CHAIN:
        base = CHAIN[0]
    if target not in CHAIN:
        return []
    s, t = CHAIN.index(base), CHAIN.index(target)
    return CHAIN[s:t + 1] if s <= t else []


@app.post("/api/promote")
def api_promote():
    """Walk the chain for the selected PR up to `target`.

    Per hop: skip if nothing to promote, stop at a manual gate, stop if checks
    aren't green, otherwise merge. Returns a step log the UI renders.
    """
    data = request.get_json(force=True) or {}
    pr_number = data.get("pr")
    source = data.get("source")             # branch name, alternative to `pr`
    target = data.get("target", "main")
    gates = data.get("gates", {})           # {branch: True=manual}
    approved = set(data.get("approved", []))  # branches the user OK'd to pass the gate

    try:
        repo = _repo()
    except (RuntimeError, GithubException) as e:
        return jsonify({"error": str(e)}), 400

    # Resolve the promotion source: an open PR, or a branch directly.
    if pr_number is not None:
        pr_row = next((p for p in gh.list_open_prs(repo) if p["number"] == pr_number), None)
        if not pr_row:
            return jsonify({"error": f"PR #{pr_number} not found"}), 404
        head = pr_row["head"]
        start_base = pr_row["base"]
    elif source:
        head = source
        if source in CHAIN:
            idx = CHAIN.index(source)
            if idx + 1 >= len(CHAIN):
                return jsonify({"error": f"'{source}' has no downstream stage to promote into"}), 400
            start_base = CHAIN[idx + 1]      # promote into the next stage
        else:
            start_base = CHAIN[0]            # feature branch → development
    else:
        return jsonify({"error": "No PR or source branch specified"}), 400

    bases = _chain_from(start_base, target)
    if not bases:
        return jsonify({"error": "Invalid target for this source"}), 400

    log: list[dict] = []
    for i, base in enumerate(bases):
        hop_head = head if i == 0 else bases[i - 1]

        # nothing to promote?
        try:
            if gh.branches_identical(repo, base, hop_head):
                log.append({"branch": base, "status": "skip", "msg": "nothing to promote"})
                continue
        except GithubException as e:
            return jsonify({"status": "error", "log": log, "error": str(e)}), 200

        # manual gate
        if gates.get(base) and base not in approved:
            log.append({"branch": base, "status": "gate", "msg": "manual gate — approval required"})
            return jsonify({"status": "gate", "stoppedAt": base, "log": log})

        # open/reuse PR + check state
        try:
            pr, _ = gh.create_or_get_pr(
                repo, base=base, head=hop_head,
                title=f"Promote {hop_head} → {base}",
                body="Opened by Deploy Pipeline dashboard.",
            )
            res = gh.branch_checks(repo, hop_head)
        except GithubException as e:
            return jsonify({"status": "error", "log": log, "error": str(e)}), 200

        if res.state == "failure":
            log.append({"branch": base, "status": "blocked", "msg": f"checks failing on {hop_head}", "pr": pr.number})
            return jsonify({"status": "blocked", "stoppedAt": base, "log": log})
        if res.state == "pending":
            log.append({"branch": base, "status": "blocked", "msg": f"checks still running on {hop_head}", "pr": pr.number})
            return jsonify({"status": "blocked", "stoppedAt": base, "log": log})

        # merge
        try:
            gh.merge_pr(repo, pr, method=CONFIG["merge_method"])
            log.append({"branch": base, "status": "merged", "msg": f"merged {hop_head} → {base}", "pr": pr.number})
        except GithubException as e:
            log.append({"branch": base, "status": "error", "msg": str(e), "pr": pr.number})
            return jsonify({"status": "error", "stoppedAt": base, "log": log})

    return jsonify({"status": "done", "log": log})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8501")))
