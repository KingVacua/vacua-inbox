# CI causes

One entry per live break. Each entry names the cause, the evidence, and the rule that stops it coming back.

## 2026-12-14 - workflow-only change started no job (K-7 / P9) - vacua-inbox

Cause (K-7): the only workflow, `validate.yml`, filters both `push` and `pull_request` on data paths (`inbox/**`, `status/**`, `registry/**`, `schema/**`). A pull request that changes only `.github/workflows/**` matches no path filter, so no job starts. That is why the action pin changes in PR #1 and PR #2 merged with zero checks.

Evidence: PR #2 ("Pin the validation workflow's checkout to a full commit SHA") changed `.github/workflows/validate.yml` only and merged with no check run. Commit 2741a75 is the result. PR #1 ("ci: pin jsonschema") changed the same file only, and commit 918bfbc is the result. Before this entry, `git ls-files .github/workflows` held one file, and both of its path filters listed data paths only.

Fix: add `.github/workflows/workflow-check.yml`. It runs on `pull_request` when `.github/workflows/**` changes, and runs `scripts/check_workflows.py`. That script parses every file in `.github/workflows/` with `yaml.safe_load` and fails on a YAML error, a missing name, trigger, job, `runs-on` or `permissions`, and an action that is not pinned to a full commit SHA. The data workflow keeps its paths and its logic; the new job does not run on data-path changes.

Final shape: the check runs on both routes, so neither route is unchecked. `pull_request` on `.github/workflows/**` covers a change before it lands. `push` on `main` with the same path filter covers a change that lands without a pull request. Both routes run the same job `check`, with the same permissions and the same pinned actions. The concurrency group is `workflow-check-${{ github.ref }}`, so a push run on `refs/heads/main` does not cancel a pull request run on `refs/pull/<number>/merge`.

Rule (P9): every repository needs one check that runs on a workflow-file change, on both the pull request and the main push. A path filter that lists only data paths leaves the workflow files unchecked. When you add a workflow or change its paths, confirm that a pull request touching only `.github/workflows/**` starts a job, and that the merge to `main` starts one too.

## 2026-12-16 - stale self-check template copies failed the canonical comparison (K-11) - pre-push-audit, Orca, VacuaInterval, automations

Cause (K-11): P22 now compares every repository's `.github/self-check/self_check.py` with the canonical `scripts/self_check.py` in this repository, and P22 also checks that each repository's `.github/workflows/self-check.yml` equals the workflow rendered from that template. Three repositories held copies that were older than the canonical file: the Orca copy was 30010 bytes, and the VacuaInterval and automations copies were 29630 bytes, against 29691 bytes for the canonical file. The difference was only in comments, except that Orca's copy and workflow still had an extra `push:` trigger and the matching `if:` condition. A copy of the canonical file alone would not have passed the render check either, because the committed `self-check.yml` files came from the older template. The nightly workflow checker therefore failed on main with three P22 findings.

Evidence: run 49691754159 (workflow `workflow checker`, job `check`, step `Check every repository`), commit 02cf1b17. The step reported stale copies of the template in `KingVacua/Orca/.github/self-check/self_check.py`, `KingVacua/VacuaInterval/.github/self-check/self_check.py` and `KingVacua/automations/.github/self-check/self_check.py`. Both the canonical file and the three copies define `workflow_text(cron, keepalive_cron)` and `NotFound`, so the canonical file did not change shape in a way that an old copy could never match; a byte diff showed the real differences in comments and (in Orca) the extra trigger. The known causes K-1 to K-10 do not fit this break: this was not a missing secret, a push race, or another workflow failure, and no repo-name line was in the diff, so ignoring a line would have weakened P22.

Fix: in each of the three repositories, the canonical `scripts/self_check.py` was copied verbatim over `.github/self-check/self_check.py`, and `.github/workflows/self-check.yml` was re-rendered from the canonical template with the two cron lines that repository already used (Orca: `9-54/15 * * * *` and `7 4 1 * *`; VacuaInterval and automations: `9,24,39,54 * * * *` and `8 4 1 * *`). The canonical file was not changed. One PR per repository (Orca #27, VacuaInterval #73, automations #19) was opened, passed every check, and was merged. With the copies in line, P22 reported 0 findings and the next workflow checker run on main passed.

Rule (K-11): when the canonical `scripts/self_check.py` changes, copy it to every repository's `.github/self-check/self_check.py` and re-render every `.github/workflows/self-check.yml` from the new canonical template in the same change, keeping each repository's own cron lines. Never edit the canonical file to match an old copy, and never weaken the comparison to hide a stale copy.

## 2026-12-25 - concurrency group keyed on the commit id cancelled nothing (K-12) - vacua-inbox

Cause (K-12): `validate.yml` and `workflow-check.yml` set `group: ${{ github.workflow }}-${{ github.ref }}-${{ github.sha }}` with `cancel-in-progress: true`. Each new commit makes a new group, so a new push never cancels the stale run for the same pull request, and old runs keep burning minutes. P74 (K-90) asks for the commit id only when `cancel-in-progress` is true, so this shape passed the guard and looked like cancellation was configured.

Evidence: the two workflow files on `main` at 2026-12-25 showed the sha group with `cancel-in-progress: true`; their jobs declare only `contents: read`, so cancellation cannot interrupt a write.

Fix: both workflows now use `group: ${{ github.workflow }}-${{ github.ref }}` with `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`: a new pull request push cancels the stale run on the same ref, and a push to `main` never cancels a run. All jobs, checks, path filters and timeouts stay unchanged.

Rule (K-12): cancel stale runs with a workflow-and-ref group and cancel only on `pull_request`; never put `github.sha` in the group together with `cancel-in-progress: true`, and never cancel a required check on `main`. Run `python3 scripts/check_workflows.py .`, `python3 -m unittest discover -s tests -p 'test_*.py'` and the canonical `scripts/check_all.py` against this checkout after changing a concurrency block.
