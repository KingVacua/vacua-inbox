"""Guard against one-time apply, patch or temporary workflow files on main."""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
ONE_TIME = re.compile(
    r"(^|[-_])(apply|patch|tmp|temp)([-_.]|$)|(^|[-_])apply[-_]|[-_]apply([-_.]|$)",
    re.IGNORECASE,
)


class NoOneTimeWorkflowTest(unittest.TestCase):
    def test_no_one_time_apply_or_patch_workflow_is_on_main(self):
        found = []
        for name in sorted(os.listdir(WORKFLOWS)):
            if not name.endswith((".yml", ".yaml")):
                continue
            if ONE_TIME.search(name):
                found.append(name)
        self.assertEqual(
            found,
            [],
            "one-time apply/patch/temp workflow files must not be added to .github/workflows: %s"
            % ", ".join(found),
        )


if __name__ == "__main__":
    unittest.main()
