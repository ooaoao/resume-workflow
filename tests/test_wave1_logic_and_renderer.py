import subprocess
import unittest
from pathlib import Path

from resume_workflow.qualification_logic import evaluate_logic


class QualificationLogicTest(unittest.TestCase):
    def setUp(self):
        self.requirements = {
            "na1": {"requirement_type": "mandatory", "applicability": "not_applicable"},
            "na2": {"requirement_type": "mandatory", "applicability": "not_applicable"},
            "pass": {
                "requirement_type": "mandatory",
                "applicability": "applicable",
                "candidate_status": "confirmed_met",
            },
            "fail": {
                "requirement_type": "mandatory",
                "applicability": "applicable",
                "candidate_status": "confirmed_not_met",
            },
            "uncertain": {
                "requirement_type": "mandatory",
                "applicability": "applicable",
                "candidate_status": "unknown",
            },
        }
        self.na_refs = [{"ref": "na1"}, {"ref": "na2"}]

    def test_or_uses_applicable_branch_when_and_subgroup_is_all_na(self):
        all_na = {"op": "AND", "children": self.na_refs}
        for ref, expected in (("fail", "FAIL"), ("uncertain", "UNCERTAIN"), ("pass", "PASS")):
            with self.subTest(ref=ref):
                logic = {"op": "OR", "children": [all_na, {"ref": ref}]}
                self.assertEqual(evaluate_logic(logic, self.requirements), expected)

    def test_all_na_group_passes_only_at_root(self):
        for op in ("AND", "OR"):
            with self.subTest(op=op):
                logic = {"op": op, "children": self.na_refs}
                self.assertEqual(evaluate_logic(logic, self.requirements), "PASS")
                self.assertEqual(
                    evaluate_logic(logic, self.requirements, depth=1), "NOT_APPLICABLE"
                )

    def test_and_uses_applicable_branch_when_or_subgroup_is_all_na(self):
        all_na = {"op": "OR", "children": self.na_refs}
        for ref, expected in (("pass", "PASS"), ("fail", "FAIL")):
            with self.subTest(ref=ref):
                logic = {"op": "AND", "children": [all_na, {"ref": ref}]}
                self.assertEqual(evaluate_logic(logic, self.requirements), expected)

    def test_deeply_nested_all_na_branch_leaves_failing_branch(self):
        all_na_or = {"op": "OR", "children": self.na_refs}
        all_na_and = {"op": "AND", "children": [all_na_or, {"ref": "na1"}]}
        failing_and = {"op": "AND", "children": [{"ref": "na2"}, {"ref": "fail"}]}
        logic = {"op": "OR", "children": [all_na_and, failing_and]}
        self.assertEqual(evaluate_logic(logic, self.requirements), "FAIL")


class RendererFontSelectorTest(unittest.TestCase):
    renderer = Path(__file__).resolve().parents[1] / "resume_workflow" / "renderer" / "render.mjs"

    def test_font_selector_includes_current_and_legacy_skill_text(self):
        source = self.renderer.read_text(encoding="utf-8")
        self.assertRegex(
            source,
            r"""DOM\.querySelectorAll['"],\s*\{[^}]*\bselector:\s*['"][^'"]*\.skill-body,\.skill-text(?=,|['"])""",
        )

    def test_renderer_passes_node_syntax_check(self):
        result = subprocess.run(["node", "--check", str(self.renderer)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
