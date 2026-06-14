# 🚀 Deploy Pipeline Dashboard

One-click promotion for a GitHub branch flow: **feature → development → uat → main**.

Each hop opens (or reuses) a pull request, waits for the repo's checks (CI + the
Groq AI review) to pass, then merges. Stages can be **auto** (merge on green) or
**manual** (pause for an approval click). Built with Streamlit + PyGithub, ships
as a Docker container so it runs locally or on any container host.

## How it works

1. Pick a feature branch.
2. Hit **Start full deploy**.
3. For each hop the dashboard:
   - opens/reuses the PR,
   - polls check runs until they pass (or fails fast),
   - **auto** stages merge immediately; **manual** stages stop and show an
     **Approve & merge** button.
4. Stops on the first failed check or aborted gate.

Default gates: `feature→development` auto, `development→uat` manual,
`uat→main` manual. Toggle any of them in the sidebar.

## Requirements

A GitHub **Personal Access Token** with `repo` + `workflow` scopes.

- Classic token: https://github.com/settings/tokens → *Generate new token (classic)*
  → check **repo** and **workflow**.
- Fine-grained: give it Read/Write on **Contents**, **Pull requests**, and read on
  **Checks/Actions** for the `mamawpsg16/portfolio` repo.

> The token needs merge rights. If a target branch has protection rules
> (required reviews/checks), the API merge obeys them — satisfy those rules or the
> merge call will be rejected.

## Two frontends

- **`app_web.py` (Flask)** — the redesigned dark-theme UI (flow bar, branch health cards,
  promote panel, slide-in Settings drawer). This is what Docker serves. **Default.**
- **`app.py` (Streamlit)** — the original dashboard. Still works; kept for reference.

Both reuse the same `github_client.py` logic.

## Run locally (Python)

Flask UI:
```bash
pip install -r requirements.txt
cp .env.example .env        # then edit .env with your token
python app_web.py           # http://localhost:8501
```

Streamlit UI (original):
```bash
streamlit run app.py        # http://localhost:8501
```

Open http://localhost:8501

## Run with Docker

```bash
cp .env.example .env        # edit with your token
docker compose up --build
```

Open http://localhost:8501

## Deploy online

The container listens on `8501`. Point any host at the Dockerfile:

- **Render / Railway / Fly.io** — connect the repo, set env vars
  `GITHUB_TOKEN` and `GITHUB_REPO`, expose port 8501.
- **Streamlit Community Cloud** — push to GitHub, add `GITHUB_TOKEN` /
  `GITHUB_REPO` under *App → Settings → Secrets*.

> ⚠️ Protect the deployed URL (host auth / private network). Anyone who can open
> it can merge to `main` using your token.

## Config (sidebar)

| Setting | Purpose |
| --- | --- |
| GitHub token / Repository | credentials + target repo |
| Merge method | merge / squash / rebase |
| Checks timeout | give up waiting for checks after N seconds |
| Poll interval | how often to re-check status |
| Grace for checks to appear | treat "no checks yet" as pass after N seconds |
| Gates | manual approval vs auto-merge per hop |
