"""One-click promotion dashboard: feature -> development -> uat -> main.

Each hop opens (or reuses) a PR, waits for CI + AI-review checks to pass, then
merges. Auto stages merge on green; manual stages pause for an approval click.
"""
from __future__ import annotations

import os
import time

import streamlit as st
from github import GithubException

import github_client as gh

st.set_page_config(page_title="Deploy Pipeline", page_icon="🚀", layout="wide")

# --- pipeline definition -------------------------------------------------
PROTECTED = {"development", "uat", "main"}

# (base/target, default gate). The source of the first hop is the chosen feature branch.
STAGE_TARGETS = [
    ("development", "auto"),
    ("uat", "manual"),
    ("main", "manual"),
]

STATE_EMOJI = {
    "success": "✅",
    "pending": "🟡",
    "failure": "❌",
    "none": "⚪",
}


# --- sidebar config ------------------------------------------------------
st.sidebar.header("⚙️ Config")
token = st.sidebar.text_input(
    "GitHub token", value=os.getenv("GITHUB_TOKEN", ""), type="password",
    help="PAT with 'repo' + 'workflow' scopes.",
)
repo_name = st.sidebar.text_input("Repository", value=os.getenv("GITHUB_REPO", "mamawpsg16/portfolio"))
merge_method = st.sidebar.selectbox("Merge method", ["merge", "squash", "rebase"], index=0)
checks_timeout = st.sidebar.number_input("Checks timeout (sec)", 60, 3600, 900, step=60)
poll_every = st.sidebar.number_input("Poll interval (sec)", 5, 60, 15, step=5)
grace = st.sidebar.number_input("Grace for checks to appear (sec)", 0, 300, 60, step=15)

st.sidebar.caption("Set per-hop manual/auto gates in the promotion path below.")


# --- helpers -------------------------------------------------------------
def build_stages(path: list[str], gate_for):
    """Turn an ordered branch path into promotion hops: path[i] → path[i+1]."""
    return [{"head": path[i], "base": path[i + 1], "gate": gate_for(i, path[i + 1])}
            for i in range(len(path) - 1)]


def wait_for_checks(repo, branch, status_box):
    """Poll until checks settle. Returns final ChecksResult."""
    deadline = time.time() + checks_timeout
    appeared_deadline = time.time() + grace
    while True:
        res = gh.branch_checks(repo, branch)
        lines = "  ".join(f"{STATE_EMOJI.get(c[1], '•')} {c[0]}" for c in res.details) or "no checks reported"
        status_box.write(f"checks: {res.passed}✅ {res.pending}🟡 {res.failed}❌ — {lines}")

        if res.state == "failure":
            return res
        if res.state == "success":
            return res
        if res.state == "none" and time.time() > appeared_deadline:
            # No checks configured for this branch — nothing to gate on.
            return res
        if time.time() > deadline:
            res.state = "failure"
            return res
        time.sleep(poll_every)


def run_pipeline(repo, stages, start_index, run_id):
    """Drive stages from start_index. Stops at a manual gate (returns index to resume)."""
    for i in range(start_index, len(stages)):
        stage = stages[i]
        head, base, gate = stage["head"], stage["base"], stage["gate"]
        approved_key = f"approved_{run_id}_{i}"

        with st.status(f"{head} → {base}", expanded=True) as box:
            # nothing to promote?
            try:
                if gh.branches_identical(repo, base, head):
                    box.update(label=f"{head} → {base} — nothing to promote ⏭️", state="complete")
                    continue
            except GithubException as e:
                box.update(label=f"{head} → {base} — compare failed", state="error")
                st.error(str(e))
                return None

            # open/reuse PR
            try:
                pr, created = gh.create_or_get_pr(
                    repo, base=base, head=head,
                    title=f"Promote {head} → {base}",
                    body="Opened by Deploy Pipeline dashboard.",
                )
                box.write(("opened" if created else "reusing") + f" PR #{pr.number}")
            except GithubException as e:
                box.update(label=f"{head} → {base} — PR failed", state="error")
                st.error(str(e))
                return None

            # wait for checks on the head branch
            res = wait_for_checks(repo, head, box)
            if res.state == "failure":
                box.update(label=f"{head} → {base} — checks failed ❌", state="error")
                st.error(f"Checks failed on {head}. Pipeline stopped. PR #{pr.number}")
                return None

            # manual gate
            if gate == "manual" and not st.session_state.get(approved_key):
                box.update(label=f"{head} → {base} — awaiting approval ✋", state="running")
                st.session_state.pipeline = {"run_id": run_id, "resume": i}
                st.session_state.await_approve = (i, head, base, pr.number)
                return i

            # merge
            try:
                gh.merge_pr(repo, pr, method=merge_method)
                box.update(label=f"{head} → {base} — merged ✅", state="complete")
            except GithubException as e:
                box.update(label=f"{head} → {base} — merge failed", state="error")
                st.error(str(e))
                return None

    st.session_state.pipeline = None
    st.session_state.await_approve = None
    final = stages[-1]["base"] if stages else "target"
    st.success(f"🎉 Pipeline complete — promoted up to {final}.")
    return None


# --- cached reads --------------------------------------------------------
# Streamlit reruns the whole script on every click. Cache the GitHub reads so
# interactions (add hop, toggle gate, pick PR) don't re-hit the API each time.
@st.cache_data(ttl=30, show_spinner=False)
def cached_branches(token: str, repo_name: str) -> list[str]:
    return gh.list_branches(gh.get_repo(token, repo_name))


@st.cache_data(ttl=30, show_spinner=False)
def cached_open_prs(token: str, repo_name: str) -> list[dict]:
    repo = gh.get_repo(token, repo_name)
    return [{k: p[k] for k in ("number", "head", "base", "title")}
            for p in gh.list_open_prs(repo)]


@st.cache_data(ttl=30, show_spinner=False)
def cached_branch_checks(token: str, repo_name: str, branch: str):
    return gh.branch_checks(gh.get_repo(token, repo_name), branch)


# --- main ----------------------------------------------------------------
st.title("🚀 Deploy Pipeline")
st.caption("feature → development → uat → main, gated on CI + AI review.")

if not token:
    st.info("Add a GitHub token in the sidebar to begin.")
    st.stop()

try:
    repo = gh.get_repo(token, repo_name)
except GithubException as e:
    st.error(f"Cannot load repo `{repo_name}`: {e}")
    st.stop()

# branch status overview
head_cols = st.columns([4, 1])
head_cols[0].subheader("Branch status")
if head_cols[1].button("🔄 Refresh"):
    st.cache_data.clear()
    st.rerun()
cols = st.columns(len(PROTECTED))
for col, br in zip(cols, ["development", "uat", "main"]):
    with col:
        try:
            res = cached_branch_checks(token, repo_name, br)
            col.metric(br, STATE_EMOJI.get(res.state, "⚪"),
                       f"{res.passed}✅ {res.pending}🟡 {res.failed}❌")
        except GithubException:
            col.metric(br, "—", "missing")

st.divider()

# pick an open PR to promote
prs = cached_open_prs(token, repo_name)
if not prs:
    st.info("No open PRs. Open a pull request in the repo first, then refresh.")
    st.stop()

pr_labels = [f"#{p['number']}  {p['head']} → {p['base']}  ·  {p['title']}" for p in prs]
idx = st.selectbox("Pending PR to promote", range(len(prs)), format_func=lambda i: pr_labels[i])
chosen = prs[idx]

# --- visual path builder -------------------------------------------------
# Seed the path from the chosen PR (head → base). Reseed when the PR changes.
if st.session_state.get("path_pr") != chosen["number"] or not st.session_state.get("path"):
    st.session_state.path = [chosen["head"], chosen["base"]]
    st.session_state.path_pr = chosen["number"]
path = st.session_state.path


def gate_for(i: int, base: str) -> str:
    """Per-hop gate: explicit checkbox wins, else manual for protected branches."""
    key = f"gate_hop_{i}"
    if key in st.session_state:
        return "manual" if st.session_state[key] else "auto"
    return "manual" if base in PROTECTED else "auto"


st.subheader("Promotion path")
for i in range(len(path) - 1):
    base = path[i + 1]
    c_label, c_gate = st.columns([3, 1])
    c_label.markdown(f"`{path[i]}` → `{base}`")
    c_gate.checkbox(
        "manual gate", value=(gate_for(i, base) == "manual"), key=f"gate_hop_{i}"
    )

# add / edit controls
branches = [b for b in cached_branches(token, repo_name) if b != path[-1]]
a1, a2, a3 = st.columns([2, 1, 1])
next_branch = a1.selectbox("Add next branch", branches, key="add_branch") if branches else None
if a1.button("➕ Add hop", disabled=not next_branch):
    path.append(next_branch)
    st.rerun()
if a2.button("↩ Remove last", disabled=len(path) <= 2):
    path.pop()
    st.session_state.pop(f"gate_hop_{len(path) - 1}", None)
    st.rerun()
if a3.button("🔄 Reset to PR"):
    for k in [k for k in st.session_state if k.startswith("gate_hop_")]:
        del st.session_state[k]
    st.session_state.path = [chosen["head"], chosen["base"]]
    st.rerun()

run_id = f"pr{chosen['number']}_" + "_".join(path)
stages = build_stages(path, gate_for)

# resume / start controls
pending = st.session_state.get("pipeline")
await_info = st.session_state.get("await_approve")
if await_info and pending and pending.get("run_id") == run_id:
    i, head, base, pr_number = await_info
    st.warning(f"✋ Manual gate: approve **{head} → {base}** (PR #{pr_number}) to continue.")
    c1, c2 = st.columns(2)
    if c1.button(f"✅ Approve & merge {head} → {base}", type="primary"):
        st.session_state[f"approved_{run_id}_{i}"] = True
        run_pipeline(repo, stages, i, run_id)
        st.cache_data.clear()  # branch status changed after merges
        st.rerun()
    if c2.button("✖️ Abort pipeline"):
        st.session_state.pipeline = None
        st.session_state.await_approve = None
        st.rerun()
else:
    if st.button("🚀 Promote along path", type="primary"):
        # clear any stale approvals for this run
        for k in list(st.session_state.keys()):
            if k.startswith(f"approved_{run_id}_"):
                del st.session_state[k]
        run_pipeline(repo, stages, 0, run_id)
        st.cache_data.clear()  # branch status changed after merges
        st.rerun()

# show planned hops
st.divider()
st.subheader("Plan")
for s in stages:
    gate_label = "✋ manual" if s["gate"] == "manual" else "⚡ auto"
    st.write(f"- `{s['head']}` → `{s['base']}`  ({gate_label})")
