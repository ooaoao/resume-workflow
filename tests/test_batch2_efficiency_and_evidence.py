"""第 2 批（3.1, 3.2 前半段 & 3.3 守卫）：列表按需读取、证据哈希去重与定点复核测试。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from resume_workflow import evidence, jobs, records, screening, storage as s


def _write_historical_record(root: Path, identity: str, spec: dict):
    deps = spec.get("dependencies", [])
    row = {
        **spec,
        "id": identity,
        "revision": spec.get("revision", s.uid()),
        "recorded_at": spec.get("recorded_at", "2026-11-18T00:00:00+00:00"),
        "evidence": evidence.capture(root, deps),
    }
    s.commit(root, {f"业务记录/{identity}/当前.json": s.json_bytes(row)})
    return row


class Batch2EfficiencyAndEvidenceTest(unittest.TestCase):
    def _seed(self, tmp_path: Path):
        root = tmp_path / "data"
        root.mkdir(parents=True, exist_ok=True)
        src = root / "来源" / "大评估文档.md"
        src.parent.mkdir(parents=True, exist_ok=True)
        big_text = "评估总表：\n" + ("这是同一份超长评估背景段落，用于检验重复引用去重效果。\n" * 400)
        src.write_text(big_text, encoding="utf-8")

        jd_a = tmp_path / "jd_a.md"
        jd_a.write_text("岗位A原文：负责品牌策划。", encoding="utf-8")
        jd_b = tmp_path / "jd_b.md"
        jd_b.write_text("岗位B原文：负责数据分析。", encoding="utf-8")

        jobs.import_job(
            root, "anta-1", jd_a,
            {"company": "安踏", "job_title": "品牌策划", "batch": "R1", "jd_status": "全文", "raw_response": {"big": "x" * 2000}},
        )
        jobs.import_job(
            root, "xp-1", jd_b,
            {"company": "小鹏汽车", "job_title": "数据分析", "batch": "2027秋招", "jd_status": "部分", "raw_response": {"big": "y" * 2000}},
        )
        return root, src, big_text

    def test_evidence_deduplication_and_backward_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, src, big_text = self._seed(Path(tmp))
            ref = {"kind": "source", "path": "来源/大评估文档.md", "quote": "评估总表"}

            # 1. 新 capture 存 value_sha256 而非内联原文，体积大幅下降
            captured = evidence.capture(root, [ref])
            self.assertEqual(len(captured), 1)
            self.assertIn("value_sha256", captured[0])
            self.assertNotIn("value", captured[0])
            self.assertLess(len(json.dumps(captured, ensure_ascii=False)), 500)
            self.assertEqual(evidence.changes(root, captured), [])

            # 2. 构造旧内联 value 格式，证明新旧混存都能准确检出 1 字节变化
            legacy_entry = {"ref": ref, "value": big_text}
            self.assertEqual(evidence.changes(root, [legacy_entry]), [])

            src.write_text(big_text + "新增一字。", encoding="utf-8")
            self.assertEqual(len(evidence.changes(root, captured)), 1)
            self.assertEqual(len(evidence.changes(root, [legacy_entry])), 1)

    def test_record_list_single_parse_shared_cache_and_summary_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, src, _ = self._seed(Path(tmp))
            # 创建两条指向同一来源的记录（1 条已关联 application，1 条未关联 application，2 条 legacy-record）
            _write_historical_record(root, "app-linked", {
                "kind": "application",
                "actor": "user",
                "data": {"state": "submitted", "submitted_at": "2026-11-19", "job_id": "anta-1", "company": "安踏"},
                "dependencies": [{"kind": "source", "path": "来源/大评估文档.md", "quote": "评估总表"}],
            })
            _write_historical_record(root, "app-unlinked", {
                "kind": "application",
                "actor": "user",
                "data": {"state": "draft_saved", "company": "未知公司", "job_title": "运营岗"},
                "dependencies": [{"kind": "source", "path": "来源/大评估文档.md", "quote": "评估总表"}],
            })
            for idx in range(2):
                _write_historical_record(root, f"leg-{idx}", {
                    "kind": "legacy-record",
                    "actor": "migrator",
                    "data": {"note": f"旧记录{idx}"},
                    "dependencies": [{"kind": "source", "path": "来源/大评估文档.md", "quote": "评估总表"}],
                })

            # 验证共享 cache：来源大文件在整个 list_records 过程中最多被 read_text 一次
            read_paths = []
            orig_read_text = Path.read_text

            def tracked_read_text(self_path, *args, **kwargs):
                if self_path == src:
                    read_paths.append(str(self_path))
                return orig_read_text(self_path, *args, **kwargs)

            with mock.patch.object(Path, "read_text", tracked_read_text):
                full_all = records.list_records(root)
            self.assertEqual(len(full_all), 4)
            self.assertEqual(len(read_paths), 1)

            # 按 kind + summary + no-check-evidence 查询
            apps_sum = records.list_records(root, kind="application", summary=True, check_evidence=False)
            self.assertEqual([r["id"] for r in apps_sum], ["app-linked", "app-unlinked"])
            self.assertTrue(all(r["review_checked"] is False and r["needs_review"] is None for r in apps_sum))
            self.assertTrue(all("evidence" not in r for r in apps_sum))

            # 未关联过滤
            unlinked = records.list_records(root, kind="application", summary=True, unlinked=True)
            self.assertEqual([r["id"] for r in unlinked], ["app-unlinked"])
            self.assertLess(len(json.dumps(apps_sum, ensure_ascii=False)), len(json.dumps(full_all, ensure_ascii=False)))

            # job list --summary 与条件过滤
            full_jobs = jobs.list_jobs(root)
            sum_jobs = jobs.list_jobs(root, summary=True)
            self.assertEqual([j["id"] for j in full_jobs], [j["id"] for j in sum_jobs])
            self.assertTrue(all("legacy" not in j for j in sum_jobs))
            self.assertLess(len(json.dumps(sum_jobs, ensure_ascii=False)), len(json.dumps(full_jobs, ensure_ascii=False)))
            self.assertEqual([j["id"] for j in jobs.list_jobs(root, summary=True, company="安踏", jd_status="全文")], ["anta-1"])
            self.assertEqual([j["id"] for j in jobs.list_jobs(root, summary=True, batch="2027秋招", jd_status="部分")], ["xp-1"])

    def test_targeted_reassessment_guard_3_3(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, _, _ = self._seed(Path(tmp))
            screening.create(root, "case-33", ["anta-1", "xp-1"])
            ev_rows = screening.record(root, "case-33", {
                "stage": "matching",
                "actor": "analyst",
                "items": [
                    {"job_id": "anta-1", "judgment": {"tier": "A", "reason": "匹配品牌策划"}},
                    {"job_id": "xp-1", "judgment": {"tier": "B", "reason": "匹配数据分析"}},
                ],
            })
            comp = screening.compare(root, "case-33", {
                "actor": "analyst",
                "reason": "对比两个岗位",
                "groups": {"recommended": ["anta-1"], "alternatives": ["xp-1"]},
                "assessment_ids": [ev_rows[0]["id"], ev_rows[1]["id"]],
            })

            # 仅修改甲岗（anta-1）JD
            old_job = jobs.open_job(root, "anta-1")
            old_jd = s.path(root, old_job["jd"]).read_text(encoding="utf-8-sig").replace("\r\n", "\n")
            jobs.update(root, "anta-1", {
                "base": old_job,
                "base_jd": old_jd,
                "jd_text": "岗位A原文：改为资深品牌与数字营销。",
                "actor": "updater",
                "reason": "更新JD测试定点复核",
            })

            st = screening.status(root, "case-33")
            by_job = {e["job_id"]: e for e in st["events"]}
            self.assertTrue(bool(by_job["anta-1"]["needs_review"]))
            self.assertEqual(by_job["xp-1"]["needs_review"], [])
            comp_st = next(c for c in st["comparisons"] if c["id"] == comp["id"])
            self.assertTrue(bool(comp_st["needs_review"]))


if __name__ == "__main__":
    unittest.main()
