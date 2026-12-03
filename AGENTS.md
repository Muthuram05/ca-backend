# Working agreement for agents

Read this before you touch anything. It applies to Claude Code, Codex and anyone else
working here, human or not.

This repository is the Reel DM Automation API (FastAPI). Render deploys it.

## The one rule: never commit to main

**Do not commit, push, amend or force-push to `main`** — not on `admin-stilltyping`, and
not on your own fork's `main`. There are no exceptions you can decide on your own. If a
change seems urgent enough to skip this, say so and ask; do not act.

A fork's `main` exists only to mirror upstream. Keep it clean so your branches stay clean.

## How a change reaches production

Remotes in a working clone: `origin` is your own fork, `upstream` is `admin-stilltyping`.

```
git fetch upstream
git checkout main && git merge --ff-only upstream/main   # never commit here
git checkout -b <type>/<short-name>                      # fix/ feat/ chore/ docs/
# ... work, with tests ...
git push origin <type>/<short-name>
gh pr create --repo admin-stilltyping/stilltyping-backend --base main
```

Then: CI must pass, and **someone other than the author approves**. Do not merge your own
pull request. Do not merge a red one.

## Before you open a pull request

```
.venv/bin/python -m pytest        # 126 tests; create the venv first if absent
```

Tests must pass locally first. If you changed behaviour, add a test that fails without
your change — a passing suite that never exercised your code proves nothing.

## What merging actually does

Merging to `main` on admin-stilltyping **deploys to production in about two minutes**.
Render builds `admin-stilltyping/stilltyping-backend` `main` directly. There is no
staging environment and no migration gate: new columns are applied on startup by
`app/database.py`.

So treat a merge as a release. Say plainly what is about to go live, and check it
afterwards rather than assuming.

## Things that have already caused outages here

- **Stale repository names.** These repos were renamed; GitHub redirects the old URLs, so
  a wrong remote keeps working while reporting a name that no longer exists. `gh repo view
  <owner>/<name>` shows the real one.
- **Missing fetch refspecs.** A remote added without one makes `git fetch` write only
  `FETCH_HEAD`, so the branch looks up to date while it is behind. Check with
  `git config --get-all remote.<name>.fetch` before trusting "up to date".
- **Reporting a deploy you did not verify.** Push is not deploy, and a green test suite is
  not a working site. Check the live URL.

## If you are unsure

Ask. A question costs a minute; a bad merge costs a production incident.
