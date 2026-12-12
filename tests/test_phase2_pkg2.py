"""二期·包 2 测试：存量证据离线无损瘦身、数据健康体检与声明式配置测试。"""
import json
import tempfile
import unittest
from pathlib import Path

from resume_workflow import cli, doctor, evidence, ingest, jobs, records, screening, storage as s, tasks


class Phase2Package2Test(unittest.TestCase):
    def test_compact_workspace_dry_run_apply_and_equivalence(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            (root / "来源").mkdir(parents=True)
            big_text = "评估文档主体：\n" + ("大量重复的评估内容段落。\n" * 600)
            (root / "来源/评估.md").write_text(big_text, encoding="utf-8")
            ref = {"kind": "source", "path": "来源/评估.md", "quote": "评估文档主体"}

            # 构造含旧内联 value 的筛选案与多条业务记录
            job_ids = []
            for i in range(15):
                jid = f"j-{i:02d}"
                jdp = tmp_path / f"{jid}.md"
                jdp.write_text(f"岗位{i}全文JD。", encoding="utf-8")
                jobs.import_job(root, jid, jdp, {"jd_status": "全文"})
                job_ids.append(jid)
                s.commit(root, {
                    f"业务记录/rec-{i:02d}/当前.json": s.json_bytes({
                        "id": f"rec-{i:02d}",
                        "kind": "legacy-record",
                        "actor": "migrator",
                        "revision": "r1",
                        "recorded_at": "2026-11-01T00:00:00+00:00",
                        "data": {"note": f"n{i}"},
                        "evidence": [{"ref": ref, "value": big_text}],
                    })
                })
            screening.create(root, "legacy-case", job_ids)
            case_obj = screening.load(root, "legacy-case")
            case_obj["events"] = [
                {
                    "id": f"ev-{i:02d}",
                    "job_id": jid,
                    "stage": "matching",
                    "actor": "old",
                    "basis": "historical",
                    "current_applicability": "NOT_REASSESSED",
                    "judgment": {"tier": "A"},
                    "evidence": [{"ref": ref, "value": big_text}],
                }
                for i, jid in enumerate(job_ids)
            ]
            s.commit(root, {"筛选/legacy-case/记录.json": s.json_bytes(case_obj)})

            rec_before = s.path(root, "筛选/legacy-case/记录.json").read_bytes()
            dry = evidence.compact_workspace(root, dry_run=True)
            self.assertEqual(dry["mode"], "dry-run")
            self.assertEqual(dry["files_compacted"], 16)
            self.assertEqual(dry["entries_compacted"], 30)
            self.assertTrue(dry["equivalence_verified"])
            # dry-run 不修改磁盘
            self.assertEqual(s.path(root, "筛选/legacy-case/记录.json").read_bytes(), rec_before)

            applied = evidence.compact_workspace(root, dry_run=False)
            self.assertEqual(applied["mode"], "applied")
            self.assertEqual(applied["entries_compacted"], 30)
            self.assertGreater(applied["compression_ratio"], 20)
            self.assertLess(applied["bytes_after"], applied["bytes_before"] * 0.05)

            # 压缩后检测无变更，改动 1 字节后依然精确检出
            self.assertEqual(screening.status(root, "legacy-case")["events"][0]["needs_review"], [])
            (root / "来源/评估.md").write_text(big_text + "改动", encoding="utf-8")
            self.assertEqual(len(screening.status(root, "legacy-case")["events"][0]["needs_review"]), 1)
            self.assertEqual(len(records.list_records(root, kind="legacy-record")[0]["needs_review"]), 1)

    def test_doctor_diagnose_and_read_only_link_suggestions(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            root.mkdir(parents=True)
            jd = tmp_path / "jd.md"
            jd.write_text("示例运动社样例品牌助理全文JD。", encoding="utf-8")
            jobs.import_job(root, "sample-brand-01", jd, {"company": "示例运动社", "job_title": "样例品牌助理", "jd_status": "全文"})

            # 写入崩溃 .dmp、未关联申请、缺报告申请、状态冲突申请、旧内联证据
            (root / "任务/t-old/版本/r1").mkdir(parents=True)
            (root / "任务/t-old/任务.json").write_bytes(s.json_bytes({
                "id": "t-old", "job_id": None, "author": "a", "purpose": "intermediate",
                "current_revision": None, "progress": [], "adoption": "prepared",
            }))
            (root / "任务/t-old/版本/r1/crash.dmp").write_bytes(b"DMP")

            s.commit(root, {
                "业务记录/app-unlinked/当前.json": s.json_bytes({
                    "id": "app-unlinked", "kind": "application", "actor": "u", "revision": "r1",
                    "recorded_at": "2026-11-18", "evidence": [{"ref": {"kind": "job", "id": "sample-brand-01"}, "value": "x"}],
                    "data": {"state": "submission_confirmed_date_unknown", "company": "示例运动社", "job_title": "样例品牌助理"},
                }),
                "业务记录/app-bad/当前.json": s.json_bytes({
                    "id": "app-bad", "kind": "application", "actor": "u", "revision": "r1",
                    "recorded_at": "2026-11-18", "evidence": [],
                    "data": {"state": "draft", "status": "submitted", "report_path": "网申材料/app-bad/missing.json"},
                }),
            })

            diag = doctor.diagnose(root, suggest_links=True)
            self.assertFalse(diag["healthy"])
            self.assertIn("index", diag)
            self.assertIn("font_subset_hint", diag["assets"])
            self.assertEqual(len(diag["tasks"]["dmp_files"]), 1)
            self.assertEqual(diag["applications"]["conflicts"][0]["id"], "app-bad")
            self.assertEqual(diag["applications"]["missing_reports"][0]["id"], "app-bad")
            self.assertEqual(diag["legacy_inline_evidence"]["record_files"], 1)
            self.assertIn("app-unlinked", diag["applications"]["unlinked_ids"])

            sugg = next(x for x in diag["link_suggestions"]["items"] if x["application_id"] == "app-unlinked")
            self.assertEqual(sugg["candidates"][0]["job_id"], "sample-brand-01")
            # 确保只读不写磁盘
            self.assertIsNone(records.show(root, "app-unlinked")["interpreted"]["links"]["job_id"])

    def test_declarative_ingest_mapping_and_platforms_cli(self):
        # 1. platforms CLI 查询
        all_p = cli.execute(cli.parser().parse_args(["platforms"]))
        self.assertIn("moka", all_p)
        self.assertIn("hotjob", all_p)
        hot = cli.execute(cli.parser().parse_args(["platforms", "--name", "hotjob"]))
        self.assertTrue(any("删除中间经历" in h for h in hot["hotjob"]["destructive_hazards"]))

        # 2. 包内声明 ingest_mapping.json 映射新字段名与自定义节标题，但仍守住防删改红线
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            pkg = tmp_path / "custom_pkg"
            (pkg / "jobs").mkdir(parents=True)
            (pkg / "ingest_mapping.json").write_text(json.dumps({
                "completeness_fields": ["custom_completeness"],
                "completeness_map": {"缺任职": "部分"},
                "known_section_headers": ["核心任务"],
                "field_aliases": {"cohort": ["corp_cohort"], "batch_status": ["corp_batch_status"]},
            }, ensure_ascii=False), encoding="utf-8")

            (pkg / "jobs/01.md").write_text(
                "---\n"
                "job_id: 'C1'\n"
                "job_title: '新公司岗'\n"
                "company: '新公司'\n"
                "source_url: 'https://example.com/c1'\n"
                "corp_cohort: '2027'\n"
                "corp_batch_status: 'open'\n"
                "custom_completeness: '缺任职'\n"
                "raw_description: |-\n"
                "  【核心任务】\n"
                "  1. 完成AI调研。\n"
                "source_visible_text: |-\n"
                "  新公司岗\n"
                "  【工作内容】\n"
                "  1. 完成AI调研。\n"
                "---\n",
                encoding="utf-8",
            )
            res = ingest.standardized(root, pkg, actor="tester")
            self.assertEqual(res["jobs"][0]["jd_status"], "部分")
            self.assertEqual(res["jobs"][0]["cohort_year"], "2027")
            self.assertEqual(res["jobs"][0]["campaign_status"], "open")
            self.assertEqual(res["jobs"][0]["text_alignment"]["mode"], "section-split-exact")

            # 改一字正文仍必须被严格拦截
            (pkg / "jobs/02_bad.md").write_text(
                "---\n"
                "job_id: 'C2'\n"
                "job_title: '篡改岗'\n"
                "company: '新公司'\n"
                "source_url: 'https://example.com/c2'\n"
                "raw_description: |-\n"
                "  【核心任务】\n"
                "  1. 完成AI系统调研。\n"
                "source_visible_text: |-\n"
                "  【工作内容】\n"
                "  1. 完成AI调研。\n"
                "---\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                ingest.standardized(root, pkg, actor="tester")


if __name__ == "__main__":
    unittest.main()
