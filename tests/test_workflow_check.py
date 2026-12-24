"""Guard the workflow-check triggers and commands."""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
WORKFLOW = REPO / '.github' / 'workflows' / 'workflow-check.yml'
REQUIRED_PATHS = {
    '.github/workflows/**',
    '.github/workflows/workflow-check.yml',
    'scripts/**',
    'hooks/**',
    'tests/**',
    'install.sh',
    'inbox/**',
    'status/**',
    'registry/**',
    'schema/**',
    '.pre-push-audit.conf.example',
}
CHECKER_COMMAND = 'python3 scripts/check_workflows.py .'
TEST_COMMAND = "python3 -m unittest discover -s tests -p 'test_*.py'"


class WorkflowCheckConfigTests(unittest.TestCase):
    def setUp(self):
        data = yaml.safe_load(WORKFLOW.read_text(encoding='utf-8'))
        self.data = data
        self.triggers = data['on'] if 'on' in data else data[True]

    def test_triggers_cover_the_files_that_are_checked(self):
        on = self.triggers
        self.assertIsInstance(on, dict)
        self.assertIn('workflow_dispatch', on)
        for event in ('pull_request', 'push'):
            self.assertIn(event, on)
            if event == 'pull_request':
                node = on[event]
                self.assertFalse(
                    isinstance(node, dict) and ('paths' in node or 'paths-ignore' in node),
                    'pull_request must run on every pull request so the required check reports',
                )
                continue
            paths = on[event].get('paths')
            self.assertIsInstance(paths, list)
            missing = REQUIRED_PATHS - set(paths)
            self.assertFalse(missing, 'missing trigger paths for %s: %s' % (event, sorted(missing)))
        self.assertIn('main', on['push'].get('branches', []))

    def test_check_job_runs_checker_and_tests(self):
        jobs = self.data.get('jobs')
        self.assertIsInstance(jobs, dict)
        self.assertIn('check', jobs)
        job = jobs['check']
        self.assertEqual(job.get('timeout-minutes'), 10)
        self.assertEqual(self.data.get('permissions'), {'contents': 'read'})
        steps = job.get('steps')
        self.assertIsInstance(steps, list)
        runs = [step.get('run') for step in steps if isinstance(step, dict)]
        self.assertIn(CHECKER_COMMAND, runs)
        self.assertIn(TEST_COMMAND, runs)
        for step in steps:
            if isinstance(step, dict) and 'uses' in step:
                uses = step['uses']
                self.assertIsInstance(uses, str)
                self.assertRegex(uses, r'@[0-9a-f]{40}$')


if __name__ == '__main__':
    unittest.main()
