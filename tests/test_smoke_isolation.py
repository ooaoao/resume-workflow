"""独立副本与隔离数据根保护测试。"""
import tempfile
import unittest
from pathlib import Path

import resume_workflow
from resume_workflow import workspace


REPO_ROOT = Path(__file__).resolve().parent.parent


class IsolationSmokeTest(unittest.TestCase):
    def test_module_and_data_root_are_isolated(self):
        loaded_pkg = Path(resume_workflow.__file__).resolve().parent
        expected_pkg = (REPO_ROOT / "resume_workflow").resolve()
        self.assertEqual(loaded_pkg, expected_pkg)

        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'workspace.json'
            root = Path(tmp) / 'sample-data'
            workspace.configure(config, root)
            self.assertEqual(workspace.resolve(config=config).resolve(), root.resolve())
            self.assertFalse(root.resolve().is_relative_to(REPO_ROOT))


if __name__ == "__main__":
    unittest.main()
