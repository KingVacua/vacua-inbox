# vacua-inbox hardening audit

Date: 2026-12-19
Branch audited: `main` at `728d575` (PR #13)
Scope: the data validation path for `inbox/`, `registry/`, `status/` and `schema/`.

## Scope note: no writer script on main

The repository has no script that creates, updates or deletes inbox, registry,
status or schema files. The only data script is the inline Python block in
`.github/workflows/validate.yml`; `scripts/check_workflows.py` checks workflow
files and does not touch data files. Messages and snapshots arrive through git
commits made by Apollyon or a person. Therefore:

- The validator was hardened and is now read-only and test-covered.
- Atomic-write, duplicate-message and lost-message rules cannot be tested here
  until an in-repo writer exists. Tests instead prove that validation failures
  and four concurrent validation runs leave every file byte-for-byte unchanged
  and produce identical output.
- `status/` was included because the old inline validator read it too.

## Findings

### IH-01: corrupt, missing or oversized schema and inbox files crashed with a traceback

The old inline validator used `json.load(open(f))` without a guard for inbox
messages and loaded the schema without any guard. A corrupt or missing schema,
or a corrupt, empty or non-UTF-8 message, raised an uncaught Python exception
and printed a traceback with local paths. Files were read with no size limit.

Fix: `scripts/validate_inbox.py` wraps file reads and JSON parsing. Missing,
empty, corrupt, wrong-type, symlink and oversized files now produce one plain
line with a repository-relative name and no traceback or local path. Limits are
1 MiB for schema/registry/status files and 256 KiB per message file.

### IH-02: entries were only loosely checked against the schema

`validate.yml` used the schema, but the schema allowed unknown fields
(`additionalProperties` was not false), had no length limits or patterns, and
`Draft7Validator` did not enforce `format: date-time` without a format checker.
An empty `id`, an invalid timestamp or an extra field passed validation.
Registry and status files were only checked as valid JSON, so a JSON array or
string was accepted.

Fix: `schema/message.schema.json` now rejects unknown fields and defines
patterns and limits. The validator checks every declared keyword itself,
including RFC 3339 timestamps with an explicit offset, and names each missing
or unknown field without printing its value. It also rejects schema keywords
it does not implement so a future schema change cannot silently weaken the
check. Registry fields, connector entries and status snapshots are checked
for required fields, types, valid dates, duplicate connector ids and valid
timestamps.

### IH-03: symlinks, odd names and path escapes were not refused

The old recursive glob followed paths without checking link types or names.
Symlinked files or folders could be read from outside the repository. Odd
connector folders, nested directories, non-JSON files and filenames that did
not match the message id were ignored or accepted.

Fix: the validator refuses symlinks at every checked level, refuses a missing
or non-directory inbox/status root, requires connector folders to match
`^[a-z0-9_]{1,32}$` and registry ids (plus `all`), requires message filenames
to match `^[a-z0-9][a-z0-9-]{0,63}\.json$`, rejects nested directories and
unexpected files, and checks `refs` paths for absolute paths, `..`, backslashes
and symlinks. Odd names are not echoed back in output.

### IH-04: field values could leak into errors and logs

Schema errors and raw Python exceptions can include field values, and a body
could be arbitrarily large. Message text, tokens and local paths must not be
echoed.

Fix: validator messages name only the path, field and rule. Test cases put
token-like markers in invalid field values, corrupt JSON, filenames and bodies
and assert that the markers never appear in stdout or stderr.

### IH-05: ids, timestamps and limits were not validated

The schema only required `id` and `created` to be strings, with no id format,
timezone or bound checks.

Fix: message `id` must match `^[a-z0-9][a-z0-9-]{0,63}$` and equal the filename
stem. `from` and `to` must name registry connectors (`to` may be `all`).
`created` and status `snapshot_at` must be valid RFC 3339 timestamps with an
offset. Registry `updated` must be a valid `YYYY-MM-DD` date. Limits: subject
1-200 chars, body 1-20000 chars, up to 20 `refs` (each 1-200 chars), up to 100
connectors, plus the byte limits above. Bad CLI arguments are refused with
exit code 2 and one plain line.

### IH-06: output order and duplicate reporting

Output is collected in sorted order by relative path and message, then
de-duplicated. Repeated runs produce identical stdout and exit codes. No
network access is used.

## Changes

- Added `scripts/validate_inbox.py` (standard library only, read-only).
- Tightened `schema/message.schema.json` with `additionalProperties: false`,
  patterns and length limits; the existing sample message remains valid.
- `.github/workflows/validate.yml` now runs the script and includes
  `scripts/validate_inbox.py` in its path filter. The unused `pip install
  jsonschema` step was removed because the validator no longer needs it.
- Added `tests/test_validate_inbox.py` with 63 tests using `unittest` and
  temporary fixture repositories. No network calls; no real repository data is
  modified. The existing pre-push hook picks up `tests/test_*.py`.
- `workflow-check.yml`, `check_workflows.py` and all other workflows were not
  changed.

## Checks run

- Tests first: 63 tests (67 failures counting subtests) failed before
  `scripts/validate_inbox.py` existed.
- `python3 -m unittest discover -s tests -p 'test_*.py'`: 63 tests, OK.
- `python3 scripts/validate_inbox.py`: OK (1 message, 1 status file, 1 registry
  file).
- `python3 scripts/check_workflows.py`: `OK;WORKFLOWS:2`.
- Local pre-push audit: PASS.

## Decisions for Jermont

1. **Limits:** confirm 256 KiB per message file, 1 MiB per schema/registry/
   status file, body 20000 chars, subject 200 chars, 20 refs, 100 connectors
   and the id/connector patterns.
2. **Strict schema:** unknown fields in messages, and empty subject/body, are
   now rejected. Confirm whether any existing sender adds extra fields.
3. **Validator dependency:** the validation workflow now uses only the
   standard library and does not install `jsonschema`. Confirm that is
   preferred over keeping the package.
4. **Writer ownership:** no writer script exists here. Confirm whether atomic
   write, duplicate and lost-message protections belong in this repository or
   stay in Apollyon's writer before those checks can be added here.
