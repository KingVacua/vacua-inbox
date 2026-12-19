#!/usr/bin/env python3
"""Validate inbox messages, status snapshots, the registry and the message schema.

The validator is read-only.  It never follows symlinks, never reads more than
the configured byte limits, and never prints field values or local paths.
Every failure is one plain line without a traceback.

Run from the repository root:

    python3 scripts/validate_inbox.py
    python3 scripts/validate_inbox.py --root /path/to/repository
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import stat
import sys
from pathlib import Path

MAX_DOC_BYTES = 1024 * 1024
MAX_MESSAGE_BYTES = 256 * 1024

SCHEMA_REL = 'schema/message.schema.json'
REGISTRY_REL = 'registry/connectors.json'

ID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')
CONNECTOR_RE = re.compile(r'^[a-z0-9_]{1,32}$')
FILENAME_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}\.json$')
STATUS_FILENAME_RE = re.compile(r'^[a-z0-9_]{1,32}\.json$')
REF_RE = re.compile(r'^[A-Za-z0-9._/-]+$')
FIELD_RE = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
DATETIME_RE = re.compile(
    r'^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?'
    r'(?:[Zz]|[+-](?:[01]\d|2[0-3]):[0-5]\d)$'
)

SCHEMA_META = {'$schema', '$id', 'title', 'description'}
SCHEMA_TYPES = {'object', 'array', 'string', 'integer', 'number', 'boolean', 'null'}
SCHEMA_KEYWORDS = {
    'type', 'required', 'properties', 'additionalProperties', 'enum', 'items',
    'pattern', 'minLength', 'maxLength', 'format', 'minItems', 'maxItems',
    'minimum', 'maximum',
}
USAGE = 'usage: validate_inbox.py [--root DIR]'


class PlainError(Exception):
    """An expected failure whose message is safe to print."""


class UsageError(Exception):
    """A bad command-line argument."""


def safe_field(name: object) -> str:
    if isinstance(name, str) and FIELD_RE.fullmatch(name):
        return name
    return '<invalid field name>'


def read_text(path: Path, max_bytes: int) -> tuple[str | None, str | None]:
    """Read a regular file without following links or reading beyond the cap."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None, 'is missing'
    except OSError:
        return None, 'cannot be read'
    if stat.S_ISLNK(st.st_mode):
        return None, 'symlink not allowed'
    if not stat.S_ISREG(st.st_mode):
        return None, 'is not a regular file'
    if st.st_size == 0:
        return None, 'is empty'
    if st.st_size > max_bytes:
        return None, f'is too large (limit {max_bytes} bytes)'
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None, 'cannot be read'
    try:
        return data.decode('utf-8'), None
    except UnicodeDecodeError:
        return None, 'is not valid UTF-8'


def parse_json(text: str) -> tuple[object | None, str | None]:
    try:
        return json.loads(text), None
    except json.JSONDecodeError as exc:
        return None, f'invalid JSON at line {exc.lineno} column {exc.colno}'
    except (RecursionError, UnicodeError):
        return None, 'invalid JSON'


def ensure_dir(root: Path, rel: str) -> None:
    path = root / rel
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise PlainError(f'{rel} is missing')
    except OSError:
        raise PlainError(f'{rel} cannot be read')
    if stat.S_ISLNK(st.st_mode):
        raise PlainError(f'{rel}: symlink not allowed')
    if not stat.S_ISDIR(st.st_mode):
        raise PlainError(f'{rel} is not a directory')


def load_core_json(root: Path, rel: str, max_bytes: int) -> dict:
    parent = rel.rsplit('/', 1)[0]
    ensure_dir(root, parent)
    text, error = read_text(root / rel, max_bytes)
    if error:
        if error == 'symlink not allowed':
            raise PlainError(f'{rel}: {error}')
        raise PlainError(f'{rel} {error}')
    value, error = parse_json(text or '')
    if error:
        raise PlainError(f'{rel} has {error}')
    if not isinstance(value, dict):
        raise PlainError(f'{rel} must hold a JSON object')
    return value


def valid_date(value: object) -> bool:
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return False
    try:
        _dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def valid_datetime(value: object) -> bool:
    if not isinstance(value, str) or not DATETIME_RE.fullmatch(value):
        return False
    try:
        _dt.datetime.fromisoformat(value.replace('Z', '+00:00').replace('z', '+00:00'))
    except ValueError:
        return False
    return True


def check_schema_node(node: object) -> None:
    if not isinstance(node, dict):
        raise PlainError(f'{SCHEMA_REL}: a schema node must be a JSON object')
    for key in sorted(node):
        value = node[key]
        if key in SCHEMA_META:
            if not isinstance(value, str):
                raise PlainError(f'{SCHEMA_REL}: field {safe_field(key)!r} must be a string')
            continue
        if key not in SCHEMA_KEYWORDS:
            raise PlainError(f"{SCHEMA_REL}: unsupported schema keyword '{safe_field(key)}'")
        if key == 'type':
            if not isinstance(value, str) or value not in SCHEMA_TYPES:
                raise PlainError(f"{SCHEMA_REL}: unsupported value for 'type'")
        elif key == 'required':
            if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
                raise PlainError(f"{SCHEMA_REL}: field 'required' must be a list of strings")
        elif key == 'properties':
            if not isinstance(value, dict):
                raise PlainError(f"{SCHEMA_REL}: field 'properties' must be a JSON object")
            for name in sorted(value):
                if not isinstance(name, str):
                    raise PlainError(f"{SCHEMA_REL}: property names must be strings")
                check_schema_node(value[name])
        elif key == 'additionalProperties':
            if not isinstance(value, bool):
                raise PlainError(
                    f"{SCHEMA_REL}: unsupported value for 'additionalProperties'")
        elif key == 'enum':
            if not isinstance(value, list) or not value:
                raise PlainError(f"{SCHEMA_REL}: field 'enum' must be a non-empty list")
        elif key == 'items':
            check_schema_node(value)
        elif key == 'pattern':
            if not isinstance(value, str):
                raise PlainError(f"{SCHEMA_REL}: field 'pattern' must be a string")
            try:
                re.compile(value)
            except re.error:
                raise PlainError(f"{SCHEMA_REL}: field 'pattern' is invalid")
        elif key in {'minLength', 'maxLength', 'minItems', 'maxItems'}:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise PlainError(f"{SCHEMA_REL}: field '{key}' must be a non-negative integer")
        elif key == 'format':
            if value != 'date-time':
                raise PlainError(f"{SCHEMA_REL}: unsupported format")
        elif key in {'minimum', 'maximum'}:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise PlainError(f"{SCHEMA_REL}: field '{key}' must be a number")


def check_schema(schema: dict) -> None:
    check_schema_node(schema)
    if schema.get('type') != 'object':
        raise PlainError(f"{SCHEMA_REL}: root type must be 'object'")
    properties = schema.get('properties')
    if not isinstance(properties, dict) or not properties:
        raise PlainError(f"{SCHEMA_REL}: root properties must not be empty")
    if 'required' in schema:
        unknown = sorted(
            name for name in schema['required']
            if isinstance(name, str) and name not in properties
        )
        if unknown:
            raise PlainError(
                f"{SCHEMA_REL}: required field '{safe_field(unknown[0])}' is not defined")


def type_matches(value: object, expected: str) -> bool:
    if expected == 'object':
        return isinstance(value, dict)
    if expected == 'array':
        return isinstance(value, list)
    if expected == 'string':
        return isinstance(value, str)
    if expected == 'integer':
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == 'number':
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == 'boolean':
        return isinstance(value, bool)
    if expected == 'null':
        return value is None
    return False


def validate_value(value: object, schema: dict, label: str | None,
                   findings: list[str]) -> None:
    expected = schema.get('type')
    if isinstance(expected, str) and not type_matches(value, expected):
        prefix = f'{label} ' if label else ''
        findings.append(f'{prefix}must be {expected}')
        return

    if 'enum' in schema and value not in schema['enum']:
        prefix = f'{label} ' if label else 'value '
        findings.append(f'{prefix}is not an allowed value')
        return

    if isinstance(value, str):
        if 'minLength' in schema and len(value) < schema['minLength']:
            findings.append(f'{label} must be at least {schema["minLength"]} characters')
        if 'maxLength' in schema and len(value) > schema['maxLength']:
            findings.append(f'{label} must be at most {schema["maxLength"]} characters')
        if 'pattern' in schema and not re.search(schema['pattern'], value):
            findings.append(f'{label} has an invalid format')
        if schema.get('format') == 'date-time' and not valid_datetime(value):
            findings.append(f'{label} is not a valid timestamp')

    if isinstance(value, list):
        if 'minItems' in schema and len(value) < schema['minItems']:
            findings.append(f'{label} must hold at least {schema["minItems"]} item(s)')
        if 'maxItems' in schema and len(value) > schema['maxItems']:
            findings.append(f'{label} must hold at most {schema["maxItems"]} item(s)')
        item_schema = schema.get('items')
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                validate_value(item, item_schema, f"{label}[{index}]", findings)

    if isinstance(value, dict):
        properties = schema.get('properties', {})
        for name in sorted(schema.get('required', [])):
            if name not in value:
                findings.append(f"missing field '{safe_field(name)}'")
        for name in sorted(value):
            if name not in properties:
                if schema.get('additionalProperties') is False:
                    findings.append(f"unknown field '{safe_field(name)}'")
        for name in sorted(value):
            if name in properties:
                validate_value(value[name], properties[name],
                               f"field '{safe_field(name)}'", findings)


def validate_registry(data: dict) -> tuple[list[tuple[str, str]], set[str]]:
    findings: list[tuple[str, str]] = []
    ids: set[str] = set()
    rel = REGISTRY_REL
    required = ('updated', 'connectors')
    allowed = set(required)
    for name in required:
        if name not in data:
            findings.append((rel, f"missing field '{name}'"))
    for name in sorted(set(data) - allowed):
        findings.append((rel, f"unknown field '{safe_field(name)}'"))
    updated = data.get('updated')
    if 'updated' in data:
        if not isinstance(updated, str):
            findings.append((rel, "field 'updated' must be a string"))
        elif not valid_date(updated):
            findings.append((rel, "field 'updated' is not a valid date"))

    connectors = data.get('connectors')
    if 'connectors' in data:
        if not isinstance(connectors, list) or not connectors:
            findings.append((rel, "field 'connectors' must be a non-empty list"))
        elif len(connectors) > 100:
            findings.append((rel, "field 'connectors' must hold at most 100 item(s)"))
        else:
            seen: set[str] = set()
            for index, item in enumerate(connectors):
                label = f'connectors[{index}]'
                if not isinstance(item, dict):
                    findings.append((rel, f'{label}: must hold a JSON object'))
                    continue
                for name in ('id', 'snapshot'):
                    if name not in item:
                        findings.append((rel, f"{label}: missing field '{name}'"))
                for name in sorted(set(item) - {'id', 'snapshot'}):
                    findings.append(
                        (rel, f"{label}: unknown field '{safe_field(name)}'"))
                cid = item.get('id')
                if 'id' in item:
                    if not isinstance(cid, str):
                        findings.append((rel, f"{label}: field 'id' must be a string"))
                    elif not CONNECTOR_RE.fullmatch(cid):
                        findings.append((rel, f"{label}: field 'id' has an invalid format"))
                    elif cid == 'all':
                        findings.append((rel, f"{label}: field 'id' must not be 'all'"))
                    else:
                        if cid in seen:
                            findings.append((rel, f"{label}: duplicate connector id '{cid}'"))
                        seen.add(cid)
                        ids.add(cid)
                snapshot = item.get('snapshot')
                if 'snapshot' in item:
                    if not isinstance(snapshot, str):
                        findings.append(
                            (rel, f"{label}: field 'snapshot' must be a string"))
                    elif not 1 <= len(snapshot) <= 200:
                        findings.append(
                            (rel, f"{label}: field 'snapshot' must be 1 to 200 characters"))
    return findings, ids


def validate_status_fields(data: dict, rel: str, connector: str,
                           findings: list[tuple[str, str]]) -> None:
    for name in ('connector', 'snapshot_at'):
        if name not in data:
            findings.append((rel, f"missing field '{name}'"))
    value = data.get('connector')
    if 'connector' in data:
        if not isinstance(value, str):
            findings.append((rel, "field 'connector' must be a string"))
        elif value != connector:
            findings.append((rel, "field 'connector' must match the filename"))
    value = data.get('snapshot_at')
    if 'snapshot_at' in data:
        if not isinstance(value, str):
            findings.append((rel, "field 'snapshot_at' must be a string"))
        elif not valid_datetime(value):
            findings.append((rel, "field 'snapshot_at' is not a valid timestamp"))


def validate_status(root: Path, registry_ids: set[str]
                    ) -> tuple[list[tuple[str, str]], int]:
    findings: list[tuple[str, str]] = []
    count = 0
    try:
        entries = sorted(os.scandir(root / 'status'), key=lambda e: e.name)
    except OSError:
        return [('status', 'cannot be read')], 0
    for entry in entries:
        name = entry.name
        path = Path(entry.path)
        try:
            st = os.lstat(path)
        except OSError:
            findings.append(('status', 'unexpected entry'))
            continue
        if name == '.gitkeep':
            if stat.S_ISLNK(st.st_mode):
                findings.append(('status/.gitkeep', 'symlink not allowed'))
            elif not stat.S_ISREG(st.st_mode):
                findings.append(('status/.gitkeep', 'is not a regular file'))
            continue
        if stat.S_ISLNK(st.st_mode):
            if STATUS_FILENAME_RE.fullmatch(name):
                findings.append((f'status/{name}', 'symlink not allowed'))
            else:
                findings.append(('status', 'invalid snapshot filename'))
            continue
        if stat.S_ISDIR(st.st_mode):
            findings.append(('status', 'unexpected directory'))
            continue
        if not stat.S_ISREG(st.st_mode):
            findings.append(('status', 'invalid snapshot filename'))
            continue
        if not STATUS_FILENAME_RE.fullmatch(name):
            findings.append(('status', 'invalid snapshot filename'))
            continue
        count += 1
        rel = f'status/{name}'
        connector = name[:-5]
        if connector not in registry_ids:
            findings.append((rel, 'connector is not in registry'))
            continue
        text, error = read_text(path, MAX_DOC_BYTES)
        if error:
            findings.append((rel, error))
            continue
        data, error = parse_json(text or '')
        if error:
            findings.append((rel, error))
            continue
        if not isinstance(data, dict):
            findings.append((rel, 'must hold a JSON object'))
            continue
        validate_status_fields(data, rel, connector, findings)
    return findings, count


def safe_ref(root: Path, value: str) -> bool:
    if not value or value.startswith('/') or '\\' in value or '\x00' in value:
        return False
    parts = value.split('/')
    if any(part in ('', '.', '..') for part in parts):
        return False
    current = root
    for part in parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            break
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode):
            return False
    return True


def validate_message(data: dict, schema: dict, stem: str,
                     registry_ids: set[str], root: Path) -> list[str]:
    findings: list[str] = []
    validate_value(data, schema, None, findings)

    value = data.get('id')
    if isinstance(value, str) and ID_RE.fullmatch(value) and value != stem:
        findings.append("field 'id' must match the filename")

    value = data.get('from')
    if isinstance(value, str) and CONNECTOR_RE.fullmatch(value):
        if value not in registry_ids:
            findings.append("field 'from' must name a registry connector")

    value = data.get('to')
    if isinstance(value, str) and CONNECTOR_RE.fullmatch(value):
        if value != 'all' and value not in registry_ids:
            findings.append("field 'to' must name 'all' or a registry connector")

    refs = data.get('refs')
    if isinstance(refs, list):
        for index, ref in enumerate(refs):
            if isinstance(ref, str) and REF_RE.fullmatch(ref):
                if not safe_ref(root, ref):
                    findings.append(
                        f"field 'refs[{index}]' is not a safe relative path")
    return findings


def validate_inbox(root: Path, schema: dict, registry_ids: set[str]
                   ) -> tuple[list[tuple[str, str]], int]:
    findings: list[tuple[str, str]] = []
    message_count = 0
    try:
        folders = sorted(os.scandir(root / 'inbox'), key=lambda e: e.name)
    except OSError:
        return [('inbox', 'cannot be read')], 0

    for folder in folders:
        name = folder.name
        path = Path(folder.path)
        try:
            st = os.lstat(path)
        except OSError:
            findings.append(('inbox', 'unexpected entry'))
            continue
        if name == '.gitkeep':
            if stat.S_ISLNK(st.st_mode):
                findings.append(('inbox/.gitkeep', 'symlink not allowed'))
            elif not stat.S_ISREG(st.st_mode):
                findings.append(('inbox/.gitkeep', 'is not a regular file'))
            continue
        if stat.S_ISLNK(st.st_mode):
            if CONNECTOR_RE.fullmatch(name):
                findings.append((f'inbox/{name}', 'symlink not allowed'))
            else:
                findings.append(('inbox', 'unexpected symlink'))
            continue
        if not stat.S_ISDIR(st.st_mode):
            findings.append(('inbox', 'unexpected file'))
            continue
        if not CONNECTOR_RE.fullmatch(name):
            findings.append(('inbox', 'invalid connector folder'))
            continue
        folder_rel = f'inbox/{name}'
        if name != 'all' and name not in registry_ids:
            findings.append((folder_rel, 'connector is not in registry'))
            continue
        try:
            children = sorted(os.scandir(path), key=lambda e: e.name)
        except OSError:
            findings.append((folder_rel, 'cannot be read'))
            continue
        for child in children:
            cname = child.name
            cpath = Path(child.path)
            try:
                cst = os.lstat(cpath)
            except OSError:
                findings.append((folder_rel, 'unexpected entry'))
                continue
            if cname == '.gitkeep':
                if stat.S_ISLNK(cst.st_mode):
                    findings.append((f'{folder_rel}/.gitkeep', 'symlink not allowed'))
                elif not stat.S_ISREG(cst.st_mode):
                    findings.append((f'{folder_rel}/.gitkeep', 'is not a regular file'))
                continue
            if stat.S_ISLNK(cst.st_mode):
                if FILENAME_RE.fullmatch(cname):
                    findings.append((f'{folder_rel}/{cname}', 'symlink not allowed'))
                else:
                    findings.append((folder_rel, 'unexpected symlink'))
                continue
            if stat.S_ISDIR(cst.st_mode):
                findings.append((folder_rel, 'unexpected directory'))
                continue
            if not stat.S_ISREG(cst.st_mode):
                findings.append((folder_rel, 'unexpected file'))
                continue
            if not FILENAME_RE.fullmatch(cname):
                if cname.endswith('.json'):
                    findings.append((folder_rel, 'invalid message filename'))
                else:
                    findings.append((folder_rel, 'unexpected file'))
                continue
            message_count += 1
            rel = f'{folder_rel}/{cname}'
            text, error = read_text(cpath, MAX_MESSAGE_BYTES)
            if error:
                findings.append((rel, error))
                continue
            data, error = parse_json(text or '')
            if error:
                findings.append((rel, error))
                continue
            if not isinstance(data, dict):
                findings.append((rel, 'must hold a JSON object'))
                continue
            stem = cname[:-5]
            for detail in sorted(set(validate_message(
                    data, schema, stem, registry_ids, root))):
                findings.append((rel, detail))

    if message_count == 0:
        findings.append(('inbox', 'no message files found'))
    return findings, message_count


def parse_args(argv: list[str]) -> Path:
    if not argv:
        return Path('.')
    if argv == ['--help']:
        print(USAGE)
        raise SystemExit(0)
    root = Path('.')
    seen_root = False
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == '--root':
            if seen_root or index + 1 >= len(argv):
                raise UsageError('--root needs a directory')
            root = Path(argv[index + 1])
            seen_root = True
            index += 2
        elif arg.startswith('-'):
            raise UsageError('unknown argument')
        else:
            raise UsageError('unexpected argument')
    return root


def validate_root(root: Path) -> int:
    schema = load_core_json(root, SCHEMA_REL, MAX_DOC_BYTES)
    check_schema(schema)
    registry_data = load_core_json(root, REGISTRY_REL, MAX_DOC_BYTES)
    registry_findings, registry_ids = validate_registry(registry_data)
    if registry_findings:
        for path, detail in sorted(set(registry_findings)):
            print(f'{path}: {detail}')
        return 1

    ensure_dir(root, 'inbox')
    ensure_dir(root, 'status')
    status_findings, status_count = validate_status(root, registry_ids)
    inbox_findings, message_count = validate_inbox(root, schema, registry_ids)
    findings = sorted(set(status_findings + inbox_findings))
    if findings:
        for path, detail in findings:
            print(f'{path}: {detail}')
        return 1
    print(f'OK: checked {message_count} message file(s), '
          f'{status_count} status file(s), 1 registry file')
    return 0


def main(argv: list[str]) -> int:
    try:
        root = parse_args(argv)
        if not root.is_dir():
            raise UsageError('root is not a directory')
        return validate_root(root)
    except UsageError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except PlainError as exc:
        print(f'error: {exc}', file=sys.stderr)
        sys.exit(1)
    except SystemExit:
        raise
    except Exception:
        print('error: validation failed', file=sys.stderr)
        sys.exit(1)
