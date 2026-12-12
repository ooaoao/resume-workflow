"""第 1 批（1.1 & 2.1）：采集包选择性入池、严格拆段对齐与逐岗 JD 完整性测试。"""
import json
import tempfile
import unittest
from pathlib import Path

from resume_workflow import ingest, jobs, materials, tasks


def _write_md(folder: Path, filename: str, front_matter: dict, body: str = "# 岗位原文\n"):
    lines = ["---"]
    for key, val in front_matter.items():
        if isinstance(val, str) and "\n" in val:
            lines.append(f"{key}: |-")
            for ln in val.splitlines():
                lines.append(f"  {ln}")
        elif isinstance(val, list):
            lines.append(f"{key}:")
            for item in val:
                lines.append(f"  - {json.dumps(item, ensure_ascii=False)}")
        else:
            lines.append(f"{key}: {json.dumps(val, ensure_ascii=False)}")
    lines.append("---")
    lines.append(body)
    target = folder / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


class Batch1IngestTest(unittest.TestCase):
    def _make_base_fm(self, job_id="J001", title="测试岗", raw=None, vis=None, **extra):
        raw_text = raw if raw is not None else "1. 负责产品策划。\n2. 本科及以上学历。"
        vis_text = vis if vis is not None else f"{title}\n广州\n{raw_text}"
        fm = {
            "job_id": job_id,
            "job_title": title,
            "company": "测试公司",
            "source_url": f"https://example.com/jobs/{job_id}",
            "raw_description": raw_text,
            "source_visible_text": vis_text,
        }
        fm.update(extra)
        return fm

    def test_selective_ingest_skips_unselected_bad_files_and_preserves_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            pkg = tmp_path / "pkg"
            _write_md(
                pkg / "jobs",
                "01_ok.md",
                self._make_base_fm(job_id="OK-1", content_completeness="complete", missing_fields=["none"]),
            )
            _write_md(
                pkg / "jobs",
                "02_bad.md",
                self._make_base_fm(
                    job_id="BAD-1",
                    raw="1. 负责AI算法研发。",
                    vis="无关页面导航文案，完全没有正文。",
                ),
            )
            ids_ok = tmp_path / "ok.json"
            ids_ok.write_text(json.dumps(["OK-1"]), encoding="utf-8")

            # 1. 只选合格 ID 成功入池且只写该 ID
            res = ingest.standardized(root, pkg, ids_file=ids_ok, id_prefix="p-", actor="tester")
            self.assertEqual(res["count"], 1)
            self.assertEqual(res["created"], 1)
            self.assertEqual(res["jobs"][0]["id"], "p-OK-1")
            self.assertEqual(res["jobs"][0]["jd_status"], "全文")
            self.assertEqual(res["jobs"][0]["missing_fields"], [])
            self.assertEqual([j["id"] for j in jobs.list_jobs(root)], ["p-OK-1"])

            # 2. 修改岗位备注后重跑合格项：复用原记录且保留备注
            note = materials.initialize(root, "岗位/p-OK-1/备注", "# Notes\n")
            materials.write_material(root, "岗位/p-OK-1/备注", note["revision"], "# Notes\n重要备注保留\n")
            res2 = ingest.standardized(root, pkg, ids_file=ids_ok, id_prefix="p-", actor="tester")
            self.assertEqual(res2["reused"], 1)
            self.assertIn("重要备注保留", materials.read_material(root, "岗位/p-OK-1/备注")["text"])

            # 3. 选问题 ID 或整批模式：明确指出 job_id / raw_description
            ids_bad = tmp_path / "bad.json"
            ids_bad.write_text(json.dumps(["BAD-1"]), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_bad:
                ingest.standardized(root, pkg, ids_file=ids_bad, actor="tester")
            self.assertIn("BAD-1", str(ctx_bad.exception))
            self.assertIn("raw_description", str(ctx_bad.exception))

            with self.assertRaises(ValueError) as ctx_all:
                ingest.standardized(root, pkg, ids_file=None, actor="tester")
            self.assertIn("BAD-1", str(ctx_all.exception))

            # 4. 重复选中 ID 或未知 ID 明确报错
            ids_dup = tmp_path / "dup.json"
            ids_dup.write_text(json.dumps(["OK-1", "OK-1"]), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_dup:
                ingest.standardized(root, pkg, ids_file=ids_dup, actor="tester")
            self.assertIn("duplicate", str(ctx_dup.exception))

            ids_miss = tmp_path / "miss.json"
            ids_miss.write_text(json.dumps(["NO-SUCH"]), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_miss:
                ingest.standardized(root, pkg, ids_file=ids_miss, actor="tester")
            self.assertIn("NO-SUCH", str(ctx_miss.exception))

    def test_section_split_exact_alignment_and_anti_fuzzy_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            pkg = tmp_path / "pkg"
            # 076 号形态：【职位描述】/【职位要求】 被改为 【岗位职责】/【任职要求】
            _write_md(
                pkg / "jobs",
                "076_like.md",
                self._make_base_fm(
                    job_id="076",
                    raw="【岗位职责】\n1、负责单证制作。\n\n【任职要求】\n1、熟悉报关流程。",
                    vis="国际物流\n【职位描述】\n1、负责单证制作。\n\n【职位要求】\n1、熟悉报关流程。",
                    content_completeness="complete",
                    missing_fields=["none"],
                ),
            )
            # 551 号形态：无方括号裸节标题 岗位职责 / 岗位要求
            _write_md(
                pkg / "jobs",
                "551_like.md",
                self._make_base_fm(
                    job_id="551",
                    raw="岗位职责\n- 负责直播出镜。\n岗位要求\n- 熟悉短视频。",
                    vis="新媒体\n【职位描述】\n- 负责直播出镜。\n\n【职位要求】\n- 熟悉短视频。",
                    content_completeness="complete",
                    missing_fields=["none"],
                ),
            )
            # 删改正文仅几个字的反例：绝不允许模糊通过
            _write_md(
                pkg / "jobs",
                "tampered.md",
                self._make_base_fm(
                    job_id="TAMPERED",
                    raw="【岗位职责】\n1、负责单证制作与审核。\n\n【任职要求】\n1、熟悉报关流程。",
                    vis="国际物流\n【职位描述】\n1、负责单证制作。\n\n【职位要求】\n1、熟悉报关流程。",
                ),
            )

            ok_ids = tmp_path / "ok.json"
            ok_ids.write_text(json.dumps(["076", "551"]), encoding="utf-8")
            res = ingest.standardized(root, pkg, ids_file=ok_ids, actor="tester")
            self.assertEqual(res["count"], 2)
            self.assertEqual(res["jobs"][0]["text_alignment"]["mode"], "section-split-exact")
            self.assertEqual(res["jobs"][1]["text_alignment"]["mode"], "section-split-exact")

            bad_ids = tmp_path / "tampered.json"
            bad_ids.write_text(json.dumps(["TAMPERED"]), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                ingest.standardized(root, pkg, ids_file=bad_ids, actor="tester")
            self.assertIn("TAMPERED", str(ctx.exception))
            self.assertIn("source_visible_text", str(ctx.exception))

    def test_per_job_completeness_propagation_and_conflict_handling(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            pkg = tmp_path / "pkg"
            _write_md(
                pkg / "jobs",
                "01_partial.md",
                self._make_base_fm(
                    job_id="P-1",
                    content_completeness="partial",
                    missing_fields=["requirement"],
                ),
            )
            _write_md(
                pkg / "jobs",
                "02_undeclared.md",
                self._make_base_fm(job_id="U-1"),
            )

            # 不传 jd_status 时：partial 透传为 部分，无声明者保留 UNKNOWN
            res = ingest.standardized(root, pkg, actor="tester")
            by_id = {row["id"]: row for row in res["jobs"]}
            self.assertEqual(by_id["P-1"]["jd_status"], "部分")
            self.assertEqual(by_id["P-1"]["missing_fields"], ["requirement"])
            self.assertEqual(by_id["U-1"]["jd_status"], "UNKNOWN")

            opened_p = jobs.open_job(root, "P-1")
            self.assertEqual(opened_p["jd_status"], "部分")
            self.assertEqual(opened_p["missing_fields"], ["requirement"])

            # 部分正文不允许直接发起正式简历制作任务
            with self.assertRaises(ValueError) as ctx_task:
                tasks.create_task(root, "t-partial", "P-1", "author1")
            self.assertIn("全文", str(ctx_task.exception))

            # 显式传入 --jd-status 全文 到独立数据根：不覆写单岗 partial，并记录冲突；无声明者可采用 fallback
            root2 = tmp_path / "data2"
            res_cli = ingest.standardized(root2, pkg, actor="tester", jd_status="全文")
            by_id2 = {row["id"]: row for row in res_cli["jobs"]}
            self.assertEqual(by_id2["P-1"]["jd_status"], "部分")
            self.assertIn("completeness_conflict", by_id2["P-1"])
            self.assertEqual(len(res_cli["completeness_conflicts"]), 1)
            self.assertEqual(by_id2["U-1"]["jd_status"], "全文")


if __name__ == "__main__":
    unittest.main()
