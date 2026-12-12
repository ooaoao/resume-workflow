"""第 1 批（2.1 门控 & 2.2）：资格条款归属、候选人事实来源校验与 OR 逻辑守卫测试。"""
import tempfile
import unittest
from pathlib import Path

from resume_workflow import jobs, materials, screening


class Batch1ScreeningTest(unittest.TestCase):
    def _setup_workspace(self, tmp_path: Path):
        root = tmp_path / "data"
        root.mkdir(parents=True, exist_ok=True)
        materials.initialize(root, "背景", "## 学历\n2027届本科在读，计算机专业。\n\n## 语言\n大学英语六级 CET-6 580分。\n")
        materials.initialize(root, "兴趣", "## 兴趣方向\n关注AI产品与游戏设计。\n")
        materials.initialize(root, "偏好", "## 城市偏好\n优先广州、上海。\n")

        jd_a = tmp_path / "jd_a.md"
        jd_a.write_text("岗位A要求：本科及以上学历；英语六级优先；具备AI产品实习经验。", encoding="utf-8")
        jd_b = tmp_path / "jd_b.md"
        jd_b.write_text("岗位B要求：硕士及以上学历；仅限法学专业。", encoding="utf-8")
        jd_partial = tmp_path / "jd_partial.md"
        jd_partial.write_text("岗位P部分正文：要求博士学历，其余要求缺失。", encoding="utf-8")

        jobs.import_job(root, "job-a", jd_a, {"jd_status": "全文"})
        jobs.import_job(root, "job-b", jd_b, {"jd_status": "全文"})
        jobs.import_job(root, "job-p", jd_partial, {"jd_status": "部分"})

        notice_a = root / "来源" / "公告A.md"
        notice_a.parent.mkdir(parents=True, exist_ok=True)
        notice_a.write_text("公司2027校招统一规定：所有研发岗要求2027届毕业；同时最多投递2个岗位。", encoding="utf-8")

        cert = root / "来源" / "个人英语成绩单.md"
        cert.write_text("个人证明：英语六级成绩580分。", encoding="utf-8")

        jobs.policy(
            root,
            "policy-a-only",
            {
                "jobs": ["job-a"],
                "text": "所有研发岗要求2027届毕业",
                "sources": [{"kind": "source", "path": "来源/公告A.md", "quote": "所有研发岗要求2027届毕业"}],
            },
        )
        screening.create(root, "case-1", ["job-a", "job-b", "job-p"])
        return root

    def _base_req(self, req_id="edu", jd_ref=None, fact_ref=None, req_type="mandatory", status="confirmed_met"):
        row = {
            "requirement_id": req_id,
            "requirement_type": req_type,
            "applicability": "applicable",
            "candidate_status": status,
            "reason": "按原文与候选人背景核对",
            "jd_ref": jd_ref or {"kind": "job", "id": "job-a", "quote": "本科及以上学历"},
        }
        if status != "unknown":
            row["fact_ref"] = fact_ref or {"kind": "material", "name": "背景", "quote": "2027届本科在读"}
        elif fact_ref is not None:
            row["fact_ref"] = fact_ref
        return row

    def test_jd_ref_policy_scope_and_fact_ref_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._setup_workspace(Path(tmp))

            # 1. 错岗 jd_ref（引用 job-b 的真实原句去判 job-a）应拒绝
            with self.assertRaises(ValueError) as ctx_wrong_job:
                screening.record(root, "case-1", {
                    "stage": "qualification",
                    "actor": "reviewer",
                    "items": [{
                        "job_id": "job-a",
                        "coverage": "complete",
                        "requirements": [self._base_req(jd_ref={"kind": "job", "id": "job-b", "quote": "硕士及以上学历"})],
                        "logic": {"op": "AND", "children": [{"ref": "edu"}]},
                    }],
                })
            self.assertIn("job-b", str(ctx_wrong_job.exception))

            # 2. 不适用本岗的共同政策（policy-a-only 只写明 job-a，用于 job-b 应拒绝）
            with self.assertRaises(ValueError) as ctx_policy:
                screening.record(root, "case-1", {
                    "stage": "qualification",
                    "actor": "reviewer",
                    "items": [{
                        "job_id": "job-b",
                        "coverage": "complete",
                        "requirements": [self._base_req(jd_ref={"kind": "policy", "id": "policy-a-only", "quote": "所有研发岗要求2027届毕业"})],
                        "logic": {"op": "AND", "children": [{"ref": "edu"}]},
                    }],
                })
            self.assertIn("policy-a-only", str(ctx_policy.exception))

            # 3. 禁止用 kind='source' 绕过 job policy 范围校验
            with self.assertRaises(ValueError) as ctx_bypass:
                screening.record(root, "case-1", {
                    "stage": "qualification",
                    "actor": "reviewer",
                    "items": [{
                        "job_id": "job-b",
                        "coverage": "complete",
                        "requirements": [self._base_req(jd_ref={"kind": "source", "path": "来源/公告A.md", "quote": "所有研发岗要求2027届毕业"})],
                        "logic": {"op": "AND", "children": [{"ref": "edu"}]},
                    }],
                })
            self.assertIn("job policy", str(ctx_bypass.exception))

            # 4. 误将岗位要求/政策/无标记公告 source 作为 fact_ref 应拒绝
            for bad_fact in (
                {"kind": "job", "id": "job-a", "quote": "本科及以上学历"},
                {"kind": "policy", "id": "policy-a-only", "quote": "所有研发岗要求2027届毕业"},
                {"kind": "source", "path": "来源/公告A.md", "quote": "所有研发岗要求2027届毕业"},
                {"kind": "material", "name": "岗位/job-b/备注", "quote": "Notes"},
            ):
                with self.assertRaises(ValueError):
                    screening.record(root, "case-1", {
                        "stage": "qualification",
                        "actor": "reviewer",
                        "items": [{
                            "job_id": "job-a",
                            "coverage": "complete",
                            "requirements": [self._base_req(fact_ref=bad_fact)],
                            "logic": {"op": "AND", "children": [{"ref": "edu"}]},
                        }],
                    })

            # 5. 本岗 JD + 适用 policy + 个人材料/candidate-proof source 应正常通过
            added = screening.record(root, "case-1", {
                "stage": "qualification",
                "actor": "reviewer",
                "items": [{
                    "job_id": "job-a",
                    "coverage": "complete",
                    "requirements": [
                        self._base_req(req_id="edu"),
                        self._base_req(
                            req_id="cohort",
                            jd_ref={"kind": "policy", "id": "policy-a-only", "quote": "所有研发岗要求2027届毕业"},
                        ),
                        self._base_req(
                            req_id="cet6",
                            req_type="priority",
                            jd_ref={"kind": "job", "id": "job-a", "quote": "英语六级优先"},
                            fact_ref={
                                "kind": "source",
                                "path": "来源/个人英语成绩单.md",
                                "fact_basis": "candidate-proof",
                                "quote": "英语六级成绩580分",
                            },
                        ),
                    ],
                    "logic": {"op": "AND", "children": [{"ref": "edu"}, {"ref": "cohort"}]},
                }],
            })
            self.assertEqual(added[0]["gate"], "PASS")

    def test_partial_jd_gating_and_or_three_value_logic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._setup_workspace(Path(tmp))

            # 1. 部分正文中已知条件均满足 -> UNCERTAIN
            res_p = screening.record(root, "case-1", {
                "stage": "qualification",
                "actor": "reviewer",
                "items": [{
                    "job_id": "job-p",
                    "coverage": "partial",
                    "requirements": [self._base_req(
                        jd_ref={"kind": "job", "id": "job-p", "quote": "其余要求缺失"},
                        status="unknown",
                    )],
                    "logic": {"op": "AND", "children": [{"ref": "edu"}]},
                }],
            })
            self.assertEqual(res_p[0]["gate"], "UNCERTAIN")

            # 2. 部分正文存在决定性硬性不符，用 complete 时提示改用 decisive；用 decisive 时记 FAIL
            with self.assertRaises(ValueError) as ctx_hint:
                screening.record(root, "case-1", {
                    "stage": "qualification",
                    "actor": "reviewer",
                    "items": [{
                        "job_id": "job-p",
                        "coverage": "complete",
                        "requirements": [self._base_req(
                            jd_ref={"kind": "job", "id": "job-p", "quote": "要求博士学历"},
                            status="confirmed_not_met",
                        )],
                        "logic": {"op": "AND", "children": [{"ref": "edu"}]},
                    }],
                })
            self.assertIn("decisive", str(ctx_hint.exception))

            res_fail = screening.record(root, "case-1", {
                "stage": "qualification",
                "actor": "reviewer",
                "items": [{
                    "job_id": "job-p",
                    "coverage": "decisive",
                    "requirements": [self._base_req(
                        jd_ref={"kind": "job", "id": "job-p", "quote": "要求博士学历"},
                        status="confirmed_not_met",
                    )],
                    "logic": {"op": "AND", "children": [{"ref": "edu"}]},
                }],
            })
            self.assertEqual(res_fail[0]["gate"], "FAIL")

            # 3. 覆盖完整的 OR 条件守卫回归：一满足一未知 -> PASS；一不符一未知 -> UNCERTAIN
            or_pass = screening.record(root, "case-1", {
                "stage": "qualification",
                "actor": "reviewer",
                "items": [{
                    "job_id": "job-a",
                    "coverage": "complete",
                    "requirements": [
                        self._base_req(req_id="r1", status="confirmed_met"),
                        self._base_req(
                            req_id="r2",
                            jd_ref={"kind": "job", "id": "job-a", "quote": "具备AI产品实习经验"},
                            status="unknown",
                        ),
                    ],
                    "logic": {"op": "OR", "children": [{"ref": "r1"}, {"ref": "r2"}]},
                }],
            })
            self.assertEqual(or_pass[0]["gate"], "PASS")

            or_unc = screening.record(root, "case-1", {
                "stage": "qualification",
                "actor": "reviewer",
                "items": [{
                    "job_id": "job-a",
                    "coverage": "complete",
                    "requirements": [
                        self._base_req(req_id="r1", status="confirmed_not_met"),
                        self._base_req(
                            req_id="r2",
                            jd_ref={"kind": "job", "id": "job-a", "quote": "具备AI产品实习经验"},
                            status="unknown",
                        ),
                    ],
                    "logic": {"op": "OR", "children": [{"ref": "r1"}, {"ref": "r2"}]},
                }],
            })
            self.assertEqual(or_unc[0]["gate"], "UNCERTAIN")


if __name__ == "__main__":
    unittest.main()
