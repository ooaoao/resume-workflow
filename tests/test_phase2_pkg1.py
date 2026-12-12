"""二期·包 1 测试：render.mjs 临时目录隔离、版本号与公开包元数据测试。"""
import tomllib
import subprocess
import unittest
from pathlib import Path

import resume_workflow
from resume_workflow import cli


REPO_ROOT = Path(__file__).resolve().parent.parent


class Phase2Package1Test(unittest.TestCase):
    def test_render_mjs_uses_os_tmpdir_and_passes_syntax_check(self):
        mjs = REPO_ROOT / "resume_workflow/renderer/render.mjs"
        text = mjs.read_text(encoding="utf-8")
        self.assertIn("os.tmpdir()", text)
        self.assertNotIn("path.join(out, '.browser-'", text)
        self.assertNotIn("profile-cleanup.txt", text)

        res = subprocess.run(["node", "--check", str(mjs)], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_version_info_and_cli_version(self):
        info = resume_workflow.version_info()
        self.assertEqual(info["version"], "0.4.0")
        self.assertEqual(Path(info["package_path"]).resolve(), (REPO_ROOT / "resume_workflow").resolve())
        parsed = cli.parser().parse_args(["version"])
        self.assertEqual(cli.execute(parsed)["version"], "0.4.0")

    def test_public_package_matches_cli_version(self):
        with (REPO_ROOT / "pyproject.toml").open("rb") as source:
            project = tomllib.load(source)["project"]
        self.assertEqual(project["version"], resume_workflow.__version__)


if __name__ == "__main__":
    unittest.main()
