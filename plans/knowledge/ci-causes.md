# CI causes

One entry per live break. Each entry names the cause, the evidence, and the rule that stops it coming back.

## 2026-12-14 - workflow-only change started no job (K-7 / P9) - vacua-inbox

Cause (K-7): the only workflow, `validate.yml`, filters both `push` and `pull_request` on data paths (`inbox/**`, `status/**`, `registry/**`, `schema/**`). A pull request that changes only `.github/workflows/**` matches no path filter, so no job starts. That is why the action pin changes in PR #1 and PR #2 merged with zero checks.

Evidence: PR #2 ("Pin the validation workflow's checkout to a full commit SHA") changed `.github/workflows/validate.yml` only and merged with no check run. Commit 2741a75 is the result. PR #1 ("ci: pin jsonschema") changed the same file only, and commit 918bfbc is the result. Before this entry, `git ls-files .github/workflows` held one file, and both of its path filters listed data paths only.

Fix: add `.github/workflows/workflow-check.yml`. It runs on `pull_request` when `.github/workflows/**` changes, and runs `scripts/check_workflows.py`. That script parses every file in `.github/workflows/` with `yaml.safe_load` and fails on a YAML error, a missing name, trigger, job, `runs-on` or `permissions`, and an action that is not pinned to a full commit SHA. The data workflow keeps its paths and its logic; the new job does not run on data-path changes.

Final shape: the check runs on both routes, so neither route is unchecked. `pull_request` on `.github/workflows/**` covers a change before it lands. `push` on `main` with the same path filter covers a change that lands without a pull request. Both routes run the same job `check`, with the same permissions and the same pinned actions. The concurrency group is `workflow-check-${{ github.ref }}`, so a push run on `refs/heads/main` does not cancel a pull request run on `refs/pull/<number>/merge`.

Rule (P9): every repository needs one check that runs on a workflow-file change, on both the pull request and the main push. A path filter that lists only data paths leaves the workflow files unchecked. When you add a workflow or change its paths, confirm that a pull request touching only `.github/workflows/**` starts a job, and that the merge to `main` starts one too.
