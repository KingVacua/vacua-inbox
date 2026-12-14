#!/usr/bin/env python3
"""Check every file in .github/workflows/.

Each file must parse with yaml.safe_load, and it must have a name, a trigger,
at least one job, permissions, and a full commit SHA pin on every action it
uses. No network access. The only import outside the standard library is
PyYAML, which reads the files.

Run from the repository root:

    python3 scripts/check_workflows.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

WORKFLOW_DIR = Path('.github/workflows')
PIN = re.compile(r'^[^@\s]+@[0-9a-f]{40}$')
SUFFIXES = ('.yml', '.yaml')

findings: list[str] = []


def add(name: str, message: str) -> None:
    findings.append(f'{name}: {message}')


def iter_uses(node):
    """Yield every `uses:` string in the document."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == 'uses' and isinstance(value, str):
                yield value
            else:
                yield from iter_uses(value)
    elif isinstance(node, list):
        for item in node:
            yield from iter_uses(item)


def get_trigger(doc):
    """Return the `on:` value. A bare `on:` key reads as the key True."""
    if 'on' in doc:
        return doc['on']
    if True in doc:
        return doc[True]
    return None


def check(name: str, path: Path) -> None:
    try:
        doc = yaml.safe_load(path.read_text(encoding='utf-8'))
    except yaml.YAMLError as exc:
        add(name, 'does not parse as YAML: ' + ' '.join(str(exc).split()))
        return

    if not isinstance(doc, dict):
        add(name, 'top level is not a mapping')
        return

    if not str(doc.get('name') or '').strip():
        add(name, 'has no name')

    if get_trigger(doc) is None:
        add(name, 'has no on: trigger')

    jobs = doc.get('jobs')
    if not isinstance(jobs, dict) or not jobs:
        add(name, 'has no jobs')
        jobs = {}

    for job_name, job in sorted(jobs.items()):
        if not isinstance(job, dict):
            add(name, f'job {job_name} is not a mapping')
            continue
        if 'uses' not in job and not str(job.get('runs-on') or '').strip():
            add(name, f'job {job_name} has no runs-on')
        if 'permissions' not in job and 'permissions' not in doc:
            add(name, f'job {job_name} has no permissions')

    for uses in iter_uses(doc):
        ref = uses.strip()
        if ref.startswith('./') or ref.startswith('docker://'):
            continue
        if not PIN.match(ref):
            add(name, f'action {ref} is not pinned to a full commit SHA')


def main() -> int:
    if not WORKFLOW_DIR.is_dir():
        print(f'{WORKFLOW_DIR} is not a directory')
        return 1

    files = sorted(
        path for path in WORKFLOW_DIR.iterdir()
        if path.is_file() and path.suffix in SUFFIXES
    )
    if not files:
        print(f'{WORKFLOW_DIR} holds no workflow file')
        return 1

    for path in files:
        check(path.relative_to(WORKFLOW_DIR).as_posix(), path)

    if findings:
        for line in findings:
            print(line)
        print(f'FAIL;WORKFLOWS:{len(files)};FINDINGS:{len(findings)}')
        return 1

    print(f'OK;WORKFLOWS:{len(files)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
