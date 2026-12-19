"""Adversarial tests for scripts/validate_inbox.py."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'scripts' / 'validate_inbox.py'
MESSAGE_REL = Path('inbox/github/gh-2026-12-14-0001.json')
MAX_DOC = 1024 * 1024
MAX_MESSAGE = 256 * 1024


class InboxCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        shutil.copytree(REPO / 'schema', self.root / 'schema')
        shutil.copytree(REPO / 'registry', self.root / 'registry')
        shutil.copytree(REPO / 'status', self.root / 'status')
        (self.root / 'inbox' / 'github').mkdir(parents=True)
        self.message = json.loads((REPO / MESSAGE_REL).read_text(encoding='utf-8'))
        self.write_message(self.message)
        self._outside = tempfile.TemporaryDirectory()
        self.outside = Path(self._outside.name)

    def tearDown(self) -> None:
        self._outside.cleanup()
        self._tmp.cleanup()

    def write_message(self, data, path: Path | None = None) -> Path:
        target = path or (self.root / MESSAGE_REL)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data), encoding='utf-8')
        return target

    def load_message(self) -> dict:
        return json.loads((self.root / MESSAGE_REL).read_text(encoding='utf-8'))

    def run_script(self, *args: str, cwd: Path | None = None):
        cmd = [sys.executable, str(SCRIPT), *args]
        return subprocess.run(
            cmd,
            cwd=str(cwd or self.root),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def assert_clean_failure(self, proc, code: int | None = None) -> str:
        text = proc.stdout + proc.stderr
        self.assertNotEqual(proc.returncode, 0)
        if code is not None:
            self.assertEqual(proc.returncode, code)
        self.assertNotIn('Traceback', text)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn(str(self.outside), text)
        self.assertNotIn(str(REPO), text)
        return text

    def assert_one_line(self, proc, needle: str) -> None:
        text = self.assert_clean_failure(proc)
        lines = [line for line in text.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, msg=repr(text))
        self.assertIn(needle, lines[0])

    def assert_has_finding(self, proc, needle: str) -> str:
        text = self.assert_clean_failure(proc)
        self.assertIn(needle, text)
        return text


class ValidRuns(InboxCase):
    def test_fixture_passes_and_is_deterministic(self) -> None:
        first = self.run_script('--root', str(self.root))
        second = self.run_script('--root', str(self.root))
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stderr, '')
        self.assertEqual(second.stdout, first.stdout)
        self.assertIn('checked 1 message file(s)', first.stdout)
        self.assertNotIn(str(self.root), first.stdout)

    def test_actual_repository_passes(self) -> None:
        proc = self.run_script(cwd=REPO)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr, '')
        self.assertIn('checked 1 message file(s)', proc.stdout)


class BrokenCoreFiles(InboxCase):
    def check_core(self, rel: str, mutate, needle: str) -> None:
        mutate(self.root / rel)
        self.assert_one_line(self.run_script('--root', str(self.root)), needle)

    def test_schema_missing(self) -> None:
        self.check_core('schema/message.schema.json', lambda p: p.unlink(),
                        'schema/message.schema.json is missing')

    def test_schema_empty(self) -> None:
        self.check_core('schema/message.schema.json', lambda p: p.write_text(''),
                        'schema/message.schema.json is empty')

    def test_schema_corrupt(self) -> None:
        self.check_core('schema/message.schema.json', lambda p: p.write_text('{'),
                        'schema/message.schema.json has invalid JSON')

    def test_schema_wrong_type(self) -> None:
        self.check_core('schema/message.schema.json', lambda p: p.write_text('[]'),
                        'schema/message.schema.json must hold a JSON object')

    def test_schema_too_large(self) -> None:
        self.check_core('schema/message.schema.json',
                        lambda p: p.write_text(' ' * (MAX_DOC + 1)),
                        'schema/message.schema.json is too large')

    def test_schema_unsupported_keyword(self) -> None:
        def mutate(p: Path) -> None:
            data = json.loads(p.read_text())
            data['oneOf'] = []
            p.write_text(json.dumps(data))
        self.check_core('schema/message.schema.json', mutate,
                        "unsupported schema keyword 'oneOf'")

    def test_registry_missing(self) -> None:
        self.check_core('registry/connectors.json', lambda p: p.unlink(),
                        'registry/connectors.json is missing')

    def test_registry_empty(self) -> None:
        self.check_core('registry/connectors.json', lambda p: p.write_text(''),
                        'registry/connectors.json is empty')

    def test_registry_corrupt(self) -> None:
        self.check_core('registry/connectors.json', lambda p: p.write_text('{'),
                        'registry/connectors.json has invalid JSON')

    def test_registry_wrong_type(self) -> None:
        self.check_core('registry/connectors.json', lambda p: p.write_text('[]'),
                        'registry/connectors.json must hold a JSON object')

    def test_registry_too_large(self) -> None:
        self.check_core('registry/connectors.json',
                        lambda p: p.write_text(' ' * (MAX_DOC + 1)),
                        'registry/connectors.json is too large')

    def test_inbox_missing(self) -> None:
        shutil.rmtree(self.root / 'inbox')
        self.assert_one_line(self.run_script('--root', str(self.root)),
                             'inbox is missing')

    def test_inbox_is_file(self) -> None:
        shutil.rmtree(self.root / 'inbox')
        (self.root / 'inbox').write_text('not a directory')
        self.assert_one_line(self.run_script('--root', str(self.root)),
                             'inbox is not a directory')

    def test_inbox_empty(self) -> None:
        shutil.rmtree(self.root / 'inbox')
        (self.root / 'inbox').mkdir()
        self.assert_one_line(self.run_script('--root', str(self.root)),
                             'no message files found')

    def test_inbox_directory_empty(self) -> None:
        (self.root / MESSAGE_REL).unlink()
        self.assert_one_line(self.run_script('--root', str(self.root)),
                             'no message files found')

    def test_status_missing(self) -> None:
        shutil.rmtree(self.root / 'status')
        self.assert_one_line(self.run_script('--root', str(self.root)),
                             'status is missing')

    def test_symlinked_schema_refused(self) -> None:
        real = self.outside / 'schema.json'
        shutil.copy(self.root / 'schema/message.schema.json', real)
        (self.root / 'schema/message.schema.json').unlink()
        (self.root / 'schema/message.schema.json').symlink_to(real)
        self.assert_one_line(self.run_script('--root', str(self.root)),
                             'schema/message.schema.json: symlink not allowed')

    def test_symlinked_registry_refused(self) -> None:
        real = self.outside / 'connectors.json'
        shutil.copy(self.root / 'registry/connectors.json', real)
        (self.root / 'registry/connectors.json').unlink()
        (self.root / 'registry/connectors.json').symlink_to(real)
        self.assert_one_line(self.run_script('--root', str(self.root)),
                             'registry/connectors.json: symlink not allowed')


class RegistryRules(InboxCase):
    def mutate_registry(self, changes: dict) -> None:
        path = self.root / 'registry/connectors.json'
        data = json.loads(path.read_text())
        data.update(changes)
        path.write_text(json.dumps(data))

    def test_missing_field_named(self) -> None:
        path = self.root / 'registry/connectors.json'
        data = json.loads(path.read_text())
        del data['updated']
        path.write_text(json.dumps(data))
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "missing field 'updated'")
        self.assertNotIn(str(self.root), text)

    def test_unknown_field_named_without_value(self) -> None:
        self.mutate_registry({'private_secret': 'sk-live-PRIVATE'})
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "unknown field 'private_secret'")
        self.assertNotIn('sk-live-PRIVATE', text)

    def test_bad_updated_date(self) -> None:
        self.mutate_registry({'updated': '2026-02-30'})
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'updated'")
        self.assertNotIn('2026-02-30', text)

    def test_connector_unknown_field_named(self) -> None:
        path = self.root / 'registry/connectors.json'
        data = json.loads(path.read_text())
        data['connectors'][0]['token'] = 'ghp_SECRETVALUE'
        path.write_text(json.dumps(data))
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "unknown field 'token'")
        self.assertNotIn('ghp_SECRETVALUE', text)

    def test_duplicate_connector_id(self) -> None:
        path = self.root / 'registry/connectors.json'
        data = json.loads(path.read_text())
        data['connectors'].append(dict(data['connectors'][0]))
        path.write_text(json.dumps(data))
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                "duplicate connector id 'github'")

    def test_bad_connector_id(self) -> None:
        path = self.root / 'registry/connectors.json'
        data = json.loads(path.read_text())
        data['connectors'][0]['id'] = '../escape'
        path.write_text(json.dumps(data))
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'id'")
        self.assertNotIn('../escape', text)

    def test_connectors_must_not_be_empty(self) -> None:
        self.mutate_registry({'connectors': []})
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                "field 'connectors'")


class MessageRules(InboxCase):
    def test_corrupt_json_is_plain_and_hides_body(self) -> None:
        (self.root / MESSAGE_REL).write_text(
            '{"id": "gh-2026-12-14-0001", "body": "sk-live-SECRET', encoding='utf-8')
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       'invalid JSON at line 1 column')
        self.assertNotIn('sk-live-SECRET', text)

    def test_empty_file_is_plain(self) -> None:
        (self.root / MESSAGE_REL).write_text('', encoding='utf-8')
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                'is empty')

    def test_wrong_top_level_type(self) -> None:
        self.write_message(['not', 'an', 'object'])
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                'must hold a JSON object')

    def test_too_large_message(self) -> None:
        (self.root / MESSAGE_REL).write_text(
            ' ' * (MAX_MESSAGE + 1), encoding='utf-8')
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                'is too large')

    def test_missing_field_named(self) -> None:
        data = self.load_message()
        del data['body']
        self.write_message(data)
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                "missing field 'body'")

    def test_unknown_field_named_without_value(self) -> None:
        data = self.load_message()
        data['preview'] = 'sk-live-UNKNOWNVALUE'
        self.write_message(data)
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "unknown field 'preview'")
        self.assertNotIn('sk-live-UNKNOWNVALUE', text)

    def test_wrong_field_type_names_field_only(self) -> None:
        data = self.load_message()
        data['body'] = 123456789
        self.write_message(data)
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'body'")
        self.assertIn('string', text)
        self.assertNotIn('123456789', text)

    def test_enum_value_not_echoed(self) -> None:
        data = self.load_message()
        data['type'] = 'sk-live-SECRETENUM'
        self.write_message(data)
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'type'")
        self.assertNotIn('sk-live-SECRETENUM', text)

    def test_bad_timestamps(self) -> None:
        for value in (
            '2026-12-14',
            '2026-12-14T07:40:00',
            '2026-02-30T07:40:00Z',
            'not-a-date',
            '2026-12-14T07:40:00+99:99',
        ):
            with self.subTest(value=value):
                data = self.load_message()
                data['created'] = value
                self.write_message(data)
                text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                               "field 'created'")
                self.assertNotIn(value, text.split(': ', 1)[1])

    def test_id_must_match_filename(self) -> None:
        data = self.load_message()
        data['id'] = 'gh-2026-12-14-0002'
        self.write_message(data)
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'id'")
        self.assertNotIn('gh-2026-12-14-0002', text)

    def test_bad_id_pattern(self) -> None:
        data = self.load_message()
        data['id'] = '../escape'
        self.write_message(data)
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'id'")
        self.assertNotIn('../escape', text)

    def test_odd_filename_refused_without_echo(self) -> None:
        bad = self.root / 'inbox/github/Bad Name.json'
        bad.write_text(json.dumps(self.load_message()))
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       'inbox/github: invalid message filename')
        self.assertNotIn('Bad Name', text)

    def test_odd_non_json_file_refused(self) -> None:
        bad = self.root / 'inbox/github/secret-note.txt'
        bad.write_text('sk-live-SECRETFILE')
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       'inbox/github: unexpected file')
        self.assertNotIn('secret-note', text)
        self.assertNotIn('sk-live-SECRETFILE', text)

    def test_nested_directory_refused(self) -> None:
        nested = self.root / 'inbox/github/sub'
        nested.mkdir()
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                'inbox/github: unexpected directory')

    def test_unknown_connector_folder_refused(self) -> None:
        unknown = self.root / 'inbox/unknown'
        unknown.mkdir()
        data = self.load_message()
        data['id'] = 'gh-2026-12-14-0002'
        (unknown / 'gh-2026-12-14-0002.json').write_text(json.dumps(data))
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       'inbox/unknown: connector is not in registry')
        self.assertNotIn('unknown', text.replace('inbox/unknown', ''))

    def test_odd_connector_folder_refused_without_echo(self) -> None:
        (self.root / 'inbox/Bad Folder').mkdir()
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       'inbox: invalid connector folder')
        self.assertNotIn('Bad Folder', text)

    def test_symlinked_message_refused_and_not_read(self) -> None:
        target = self.outside / 'message.json'
        data = self.load_message()
        data['subject'] = 'sk-live-SECRETSUBJECT'
        target.write_text(json.dumps(data))
        link = self.root / 'inbox/github/gh-2026-12-14-0002.json'
        link.symlink_to(target)
        text = self.assert_has_finding(
            self.run_script('--root', str(self.root)),
            'inbox/github/gh-2026-12-14-0002.json: symlink not allowed')
        self.assertNotIn('sk-live-SECRETSUBJECT', text)

    def test_symlinked_connector_folder_refused(self) -> None:
        target = self.outside / 'render'
        target.mkdir()
        data = self.load_message()
        data['id'] = 'gh-2026-12-14-0002'
        (target / 'gh-2026-12-14-0002.json').write_text(json.dumps(data))
        (self.root / 'inbox/render').symlink_to(target)
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                'inbox/render: symlink not allowed')

    def test_from_must_be_registry_connector_without_value(self) -> None:
        data = self.load_message()
        data['from'] = 'sk_secret_token'
        self.write_message(data)
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'from'")
        self.assertNotIn('sk_secret_token', text)

    def test_to_must_be_all_or_registry_connector(self) -> None:
        data = self.load_message()
        data['to'] = 'sk_secret_token'
        self.write_message(data)
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'to'")
        self.assertNotIn('sk_secret_token', text)

    def test_refs_path_escape_refused_without_value(self) -> None:
        data = self.load_message()
        data['refs'] = ['../sk-live-REFESCAPE']
        self.write_message(data)
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'refs[0]'")
        self.assertNotIn('sk-live-REFESCAPE', text)

    def test_body_limit_does_not_echo_text(self) -> None:
        data = self.load_message()
        data['body'] = ('sk-live-SECRETBODY ' * 2000)
        self.write_message(data)
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'body'")
        self.assertNotIn('sk-live-SECRETBODY', text)


class StatusRules(InboxCase):
    def test_corrupt_status_plain(self) -> None:
        (self.root / 'status/github.json').write_text('{"secret": "sk-live-STATUS')
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       'status/github.json: invalid JSON')
        self.assertNotIn('sk-live-STATUS', text)

    def test_status_wrong_type(self) -> None:
        (self.root / 'status/github.json').write_text('[]')
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                'status/github.json: must hold a JSON object')

    def test_status_missing_and_bad_fields(self) -> None:
        path = self.root / 'status/github.json'
        data = json.loads(path.read_text())
        del data['connector']
        data['snapshot_at'] = 'not-a-date'
        path.write_text(json.dumps(data))
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "missing field 'connector'")
        self.assertIn("field 'snapshot_at'", text)
        self.assertNotIn('not-a-date', text)

    def test_status_connector_mismatch(self) -> None:
        path = self.root / 'status/github.json'
        data = json.loads(path.read_text())
        data['connector'] = 'render'
        path.write_text(json.dumps(data))
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       "field 'connector' must match the filename")
        self.assertNotIn('render', text)

    def test_status_unknown_connector_file(self) -> None:
        src = self.root / 'status/github.json'
        data = json.loads(src.read_text())
        data['connector'] = 'nope'
        (self.root / 'status/nope.json').write_text(json.dumps(data))
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                'status/nope.json: connector is not in registry')

    def test_status_odd_filename_refused_without_echo(self) -> None:
        shutil.copy(self.root / 'status/github.json', self.root / 'status/Bad Name.json')
        text = self.assert_has_finding(self.run_script('--root', str(self.root)),
                                       'status: invalid snapshot filename')
        self.assertNotIn('Bad Name', text)

    def test_status_symlink_refused(self) -> None:
        target = self.outside / 'github.json'
        shutil.copy(self.root / 'status/github.json', target)
        (self.root / 'status/github.json').unlink()
        (self.root / 'status/github.json').symlink_to(target)
        self.assert_has_finding(self.run_script('--root', str(self.root)),
                                'status/github.json: symlink not allowed')


class BadArguments(InboxCase):
    def test_unknown_option(self) -> None:
        proc = self.run_script('--nope')
        self.assert_one_line(proc, 'unknown argument')
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, '')

    def test_root_without_value(self) -> None:
        proc = self.run_script('--root')
        self.assert_one_line(proc, '--root needs a directory')
        self.assertEqual(proc.returncode, 2)

    def test_unexpected_positional(self) -> None:
        proc = self.run_script('extra')
        self.assert_one_line(proc, 'unexpected argument')
        self.assertEqual(proc.returncode, 2)

    def test_root_missing_directory(self) -> None:
        proc = self.run_script('--root', str(self.root / 'missing'))
        self.assert_one_line(proc, 'root is not a directory')
        self.assertEqual(proc.returncode, 2)

    def test_root_is_file(self) -> None:
        proc = self.run_script('--root', str(self.root / MESSAGE_REL))
        self.assert_one_line(proc, 'root is not a directory')
        self.assertEqual(proc.returncode, 2)


class DeterminismAndReadOnly(InboxCase):
    def test_output_is_sorted_by_path(self) -> None:
        for name, field in (('gh-2026-12-14-0003.json', 'body'),
                            ('gh-2026-12-14-0002.json', 'subject')):
            data = self.load_message()
            data['id'] = name[:-5]
            del data[field]
            self.write_message(data, self.root / 'inbox/github' / name)
        proc = self.run_script('--root', str(self.root))
        text = self.assert_clean_failure(proc)
        lines = [line for line in text.splitlines() if line.strip()]
        self.assertTrue(lines)
        self.assertEqual(lines, sorted(lines))
        self.assertIn('gh-2026-12-14-0002.json', lines[0])
        self.assertEqual(self.run_script('--root', str(self.root)).stdout, proc.stdout)

    def test_failed_run_leaves_files_intact_and_concurrent_runs_agree(self) -> None:
        data = self.load_message()
        del data['body']
        self.write_message(data)
        before = self.snapshot()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            procs = list(pool.map(lambda _: self.run_script('--root', str(self.root)),
                                  range(4)))
        texts = {proc.stdout + proc.stderr for proc in procs}
        self.assertEqual(len(texts), 1)
        text = texts.pop()
        self.assertNotIn('Traceback', text)
        self.assertIn("missing field 'body'", text)
        for proc in procs:
            self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.snapshot(), before)

    def snapshot(self) -> dict:
        result = {}
        for path in sorted(self.root.rglob('*')):
            if path.is_file() and not path.is_symlink():
                rel = path.relative_to(self.root).as_posix()
                result[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
            elif path.is_symlink():
                result[path.relative_to(self.root).as_posix()] = 'symlink'
        return result


if __name__ == '__main__':
    unittest.main()
