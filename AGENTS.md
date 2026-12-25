# AGENTS.md - KingVacua/vacua-inbox

## Process rules

- Work on a branch; never commit to `main`.
- Open a pull request; merge only when every job passed (green). Never merge red.
- Never weaken, skip or remove a check, a guard or a required job.
- Leave other workflows, deploy workflows and branch protection alone unless the task names them.
- Add every CI cause to `plans/knowledge/ci-causes.md` in its existing short form: heading with date, title and K number, then Cause, Evidence, Fix and Rule.
- No bypass, no token in argv, no force-push, no `--no-verify` in CI, no `|| true` on a validation command.
- This repository stores no secrets, tokens or raw financial account data.

## Local checks before push

- Validate messages, status and registry JSON: `python3 scripts/validate_inbox.py`.
- Workflow files: `python3 scripts/check_workflows.py .` (needs `pyyaml==6.0.2`).
- Tests: `python3 -m unittest discover -s tests -p 'test_*.py'`.
- Pre-push hook: `bash hooks/pre-push-audit.sh --check`.

## When a job fails

- Read the failing job log and the matching K entry in `plans/knowledge/ci-causes.md`.
- Reproduce locally with the commands above, fix the cause, never silence the job, then push and wait for every job to pass.

## Required checks on main

- `validate` (`.github/workflows/validate.yml`) and `check` (`.github/workflows/workflow-check.yml`).
- A workflow-file change must trigger `workflow-check.yml` through its path filter (P9).
