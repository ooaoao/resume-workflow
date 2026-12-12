"""Wave 3 WP-3B scaling tests: dual job layout, lazy notes (Contract C), chunked ingest, screening unification, and index_db wiring."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

from resume_workflow import (
    index_db,
    ingest,
    jobs,
    legacy,
    materials,
    render,
    screening,
    storage as s,
    tasks,
)


def _write_pkg_md(folder: Path, filename: str, front_matter: dict, body: str = "# 岗位原文\n"):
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


class Wave3ScalingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.root = self.tmp_path / "data"
        self.root.mkdir(parents=True, exist_ok=True)

    def _init_primary_materials(self):
        materials.initialize(self.root, "背景", "## 一、教育经历\n- 2027届硕士，计算机专业。\n\n## 二、实习经历\n- 负责数据分析与增长实验。\n")
        materials.initialize(self.root, "兴趣", "## 兴趣\n- AI 产品与数据平台。\n")
        materials.initialize(self.root, "偏好", "## 偏好\n- 深圳、广州。\n")

    def test_1_dual_layout_and_global_job_id_uniqueness(self):
        self._init_primary_materials()
        jd_flat = self.tmp_path / "jd_flat.md"
        jd_flat.write_text("扁平岗位JD：负责核心推荐策略与C++高性能服务。", encoding="utf-8")
        jd_bucket = self.tmp_path / "jd_bucket.md"
        jd_bucket.write_text("分桶岗位JD：负责数据分析与商业化产品运营。", encoding="utf-8")

        # 1) Single-job import defaults to flat layout 岗位/<id>/
        flat_row = jobs.import_job(
            self.root,
            "flat-job-1",
            jd_flat,
            {"company": "甲公司", "job_title": "算法工程师", "jd_status": "全文"},
        )
        self.assertEqual(jobs.job_dir_rel(self.root, "flat-job-1"), "岗位/flat-job-1")
        self.assertEqual(flat_row["jd"], "岗位/flat-job-1/JD_原始.md")
        self.assertTrue((self.root / "岗位/flat-job-1/岗位.json").is_file())

        # 2) Bucketed import writes to 岗位/批次/<safe_batch>/<id>/
        bucket_row = jobs.import_job(
            self.root,
            "bucket-job-1",
            jd_bucket,
            {"company": "乙公司", "job_title": "商业化产品经理", "jd_status": "全文", "locations": ["深圳"]},
            batch="2026_秋招:第一批",
        )
        expected_bucket_dir = "岗位/批次/2026_秋招_第一批/bucket-job-1"
        self.assertEqual(jobs.job_dir_rel(self.root, "bucket-job-1"), expected_bucket_dir)
        self.assertEqual(bucket_row["jd"], f"{expected_bucket_dir}/JD_原始.md")
        self.assertTrue((self.root / expected_bucket_dir / "岗位.json").is_file())

        # Resolve bucketed job BEFORE workspace.db exists (directory scan fallback)
        self.assertFalse(index_db.db_path(self.root).exists())
        self.assertEqual(jobs.open_job(self.root, "bucket-job-1")["id"], "bucket-job-1")

        # 3) list_jobs auto-ensures index_db, works for flat + bucketed + FTS5 q search
        all_summaries = jobs.list_jobs(self.root, summary=True)
        self.assertEqual([r["id"] for r in all_summaries], ["bucket-job-1", "flat-job-1"])
        self.assertTrue(index_db.db_path(self.root).is_file())

        fts_hits = jobs.list_jobs(self.root, summary=True, q="商业化产品运营")
        self.assertEqual([r["id"] for r in fts_hits], ["bucket-job-1"])
        full_hits = jobs.list_jobs(self.root, summary=False, company="甲公司")
        self.assertEqual([r["id"] for r in full_hits], ["flat-job-1"])

        # 4) Global job_id uniqueness: existing flat job cannot be duplicated into a batch bucket
        self.assertEqual(
            jobs.job_dir_for_write(self.root, "flat-job-1", batch="new-batch"),
            "岗位/flat-job-1",
        )
        reused_flat = jobs.import_job(
            self.root,
            "flat-job-1",
            jd_flat,
            {"company": "甲公司", "job_title": "算法工程师", "jd_status": "全文"},
            resume_existing=True,
            batch="new-batch",
        )
        self.assertEqual(reused_flat["jd"], "岗位/flat-job-1/JD_原始.md")
        self.assertFalse((self.root / "岗位/批次/new-batch/flat-job-1/岗位.json").exists())

        # Existing bucketed job also cannot be duplicated into another batch bucket
        self.assertEqual(
            jobs.job_dir_for_write(self.root, "bucket-job-1", batch="another-batch"),
            expected_bucket_dir,
        )
        with self.assertRaises(FileExistsError):
            jobs.import_job(
                self.root,
                "bucket-job-1",
                jd_bucket,
                {"company": "乙公司", "job_title": "商业化产品经理", "jd_status": "全文"},
                resume_existing=False,
                batch="another-batch",
            )

        # 5) jobs.update works on bucketed job and syncs index_db
        opened_bucket = jobs.open_job(self.root, "bucket-job-1")
        updated = jobs.update(
            self.root,
            "bucket-job-1",
            {
                "base": opened_bucket,
                "actor": "tester",
                "availability": "closed",
            },
        )
        self.assertEqual(updated["availability"], "closed")
        self.assertEqual(
            [r["id"] for r in jobs.list_jobs(self.root, summary=True, availability="closed")],
            ["bucket-job-1"],
        )

    def test_2_contract_c_lazy_notes_and_tasks_lifecycle(self):
        self._init_primary_materials()
        jd_path = self.tmp_path / "jd.md"
        jd_path.write_text("全文JD：负责数据平台建设与实验评估。", encoding="utf-8")
        jobs.import_job(
            self.root,
            "lazy-job",
            jd_path,
            {"company": "丙公司", "job_title": "数据产品经理", "jd_status": "全文"},
            batch="2026_春招",
        )
        bucket_dir = self.root / "岗位/批次/2026_春招/lazy-job"
        self.assertTrue((bucket_dir / "岗位.json").is_file())
        # No 备注.md created on import
        self.assertFalse((bucket_dir / "备注.md").exists())
        self.assertFalse((self.root / "岗位/lazy-job/备注.md").exists())

        # peek_material treats missing job note as empty without FileNotFoundError
        note_name = "岗位/lazy-job/备注"
        peeked = materials.peek_material(self.root, note_name)
        self.assertEqual(
            peeked,
            {
                "name": note_name,
                "path": "岗位/批次/2026_春招/lazy-job/备注.md",
                "exists": False,
                "text": "",
                "revision": None,
                "dirty": False,
            },
        )
        # Non-note material still raises FileNotFoundError when missing_ok=False
        with self.assertRaises(FileNotFoundError):
            materials.peek_material(self.root, "主资料不存在") if False else materials.peek_material(
                self.tmp_path / "empty_root", "背景"
            )

        # Create task and save_revision without any 备注.md file on disk
        index_db.ensure_index(self.root)
        tasks.create_task(self.root, "task-lazy", "lazy-job", "author1")
        rev1 = tasks.save_revision(
            self.root,
            "task-lazy",
            {
                "materials": ["背景", "兴趣", "偏好"],
                "content": {"header": {"name": "测试"}, "sections": []},
                "config": {"theme": "default"},
            },
            "author1",
        )["revision"]
        _, work1 = tasks.get_revision(self.root, "task-lazy", rev1)
        self.assertNotIn(note_name, work1["material_revisions"])

        # inputs and open_task succeed cleanly when 备注.md is absent
        inp1 = tasks.inputs(self.root, "task-lazy")
        self.assertFalse(inp1["current"]["job_notes"]["exists"])
        self.assertEqual(inp1["current"]["job_notes"]["text"], "")
        opened1 = tasks.open_task(self.root, "task-lazy")
        self.assertEqual(opened1["needs_review"], [])

        # Lazily create 备注.md via materials.initialize -> placed in exact bucket directory
        init_note = materials.initialize(self.root, note_name, "# Notes\n重点突出增长实验经验。\n")
        self.assertTrue((bucket_dir / "备注.md").is_file())
        self.assertEqual(init_note["path"], "岗位/批次/2026_春招/lazy-job/备注.md")

        # jobs.overview reads the bucketed note and reports has_custom_notes=True
        ov = jobs.overview(self.root, "lazy-job")
        self.assertTrue(ov["job"]["has_custom_notes"])
        self.assertEqual(ov["job"]["notes_path"], str(bucket_dir / "备注.md"))

        # open_task detects that a note was created after rev1 was saved
        opened2 = tasks.open_task(self.root, "task-lazy")
        self.assertIn(note_name, opened2["needs_review"])

        # Saving rev2 now binds the existing note revision and snapshots 依据/岗位备注.md
        rev2 = tasks.save_revision(
            self.root,
            "task-lazy",
            {
                "materials": ["背景", "兴趣", "偏好"],
                "content": {"header": {"name": "测试"}, "sections": []},
                "config": {"theme": "default"},
            },
            "author1",
        )["revision"]
        folder2, work2 = tasks.get_revision(self.root, "task-lazy", rev2)
        self.assertEqual(work2["material_revisions"][note_name], init_note["revision"])
        self.assertIn("重点突出增长实验经验", (folder2 / "依据/岗位备注.md").read_text(encoding="utf-8"))
        self.assertEqual(tasks.open_task(self.root, "task-lazy")["needs_review"], [])

    def test_3_chunked_batch_ingest_and_import_pool_with_index_sync(self):
        index_db.ensure_index(self.root)
        pkg = self.tmp_path / "campus_2026_batch"
        for i in range(1, 5):
            raw = f"1. 负责核心模块开发 {i}。\n2. 熟悉分布式系统。"
            _write_pkg_md(
                pkg / "jobs",
                f"0{i}.md",
                {
                    "job_id": f"B-{i}",
                    "job_title": f"后端研发工程师-{i}",
                    "company": "丁公司",
                    "batch": "丁公司2026秋招",
                    "source_url": f"https://example.com/jobs/{i}",
                    "content_completeness": "complete",
                    "missing_fields": ["none"],
                    "raw_description": raw,
                    "source_visible_text": f"后端研发工程师-{i}\n深圳\n{raw}",
                },
            )

        with patch.object(s, "commit_chunked", wraps=s.commit_chunked) as mocked_chunked:
            res = ingest.standardized(self.root, pkg, id_prefix="ding-", actor="tester")
        self.assertEqual(mocked_chunked.call_count, 1)
        self.assertEqual(res["count"], 4)
        self.assertEqual(res["created"], 4)
        self.assertEqual(res["reused"], 0)

        for i in range(1, 5):
            jid = f"ding-B-{i}"
            rel_dir = f"岗位/批次/丁公司2026秋招/{jid}"
            self.assertEqual(jobs.job_dir_rel(self.root, jid), rel_dir)
            self.assertTrue((self.root / rel_dir / "岗位.json").is_file())
            self.assertFalse((self.root / rel_dir / "备注.md").exists())

        # Verify workspace.db was updated automatically
        indexed = jobs.list_jobs(self.root, summary=True, company="丁公司")
        self.assertEqual(len(indexed), 4)

        # Lazily write a note for ding-B-1 using write_material(base_revision=None), then re-ingest
        saved_note = materials.write_material(
            self.root, "岗位/ding-B-1/备注", None, "# Notes\n已投递意向部门\n"
        )
        self.assertEqual(saved_note["status"], "saved")
        res_again = ingest.standardized(self.root, pkg, id_prefix="ding-", actor="tester")
        self.assertEqual(res_again["created"], 0)
        self.assertEqual(res_again["reused"], 4)
        self.assertIn("已投递意向部门", materials.peek_material(self.root, "岗位/ding-B-1/备注")["text"])

        # Also test jobs.import_pool chunked commit into 岗位/批次/<batch>/<id>/
        pool_dir = self.tmp_path / "legacy_pool"
        pool_dir.mkdir(parents=True)
        (pool_dir / "jd1.md").write_text("池岗位1全文JD", encoding="utf-8")
        (pool_dir / "jd2.md").write_text("池岗位2全文JD", encoding="utf-8")
        pool_file = pool_dir / "岗位清单.json"
        pool_file.write_text(
            json.dumps(
                {
                    "batch": "pool-batch-1",
                    "positions": [
                        {"seq": 1, "company": "戊公司", "job_title": "池岗1", "jd_status": "全文", "jd_file": "jd1.md"},
                        {"seq": 2, "company": "戊公司", "job_title": "池岗2", "jd_status": "全文", "jd_file": "jd2.md"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        with patch.object(s, "commit_chunked", wraps=s.commit_chunked) as mocked_pool_chunked:
            pool_rows = jobs.import_pool(self.root, pool_file)
        self.assertEqual(mocked_pool_chunked.call_count, 1)
        self.assertEqual(len(pool_rows), 2)
        self.assertEqual(jobs.job_dir_rel(self.root, "pool-batch-1--1"), "岗位/批次/pool-batch-1/pool-batch-1--1")
        self.assertFalse((self.root / "岗位/批次/pool-batch-1/pool-batch-1--1/备注.md").exists())
        self.assertEqual(
            [r["id"] for r in jobs.list_jobs(self.root, summary=True, company="戊公司")],
            ["pool-batch-1--1", "pool-batch-1--2"],
        )

    def test_4_screening_unification_brief_dedup_bucketed_jd_ref_and_gates_sync(self):
        self._init_primary_materials()
        index_db.ensure_index(self.root)
        shared_jd = self.tmp_path / "shared_jd.md"
        shared_jd.write_text("岗位要求：硕士及以上学历；熟悉数据分析。", encoding="utf-8")
        for jid in ("sc-1", "sc-2", "sc-3"):
            jobs.import_job(
                self.root,
                jid,
                shared_jd,
                {"company": "己公司", "job_title": f"分析师-{jid}", "jd_status": "全文"},
                batch="batch-sc",
            )
        # Add a job-local supplementary source inside bucketed job directory for sc-1
        supp_rel = f"{jobs.job_dir_rel(self.root, 'sc-1')}/补充说明.md"
        supp_file = self.root / supp_rel
        supp_file.write_text("本岗专项说明：接受计算机专业应届生。", encoding="utf-8")

        screening.create(self.root, "case-sc", ["sc-1", "sc-2", "sc-3"])

        # 1) brief deduplicates identical JD texts across 3 jobs into 1 document slot
        br = screening.brief(self.root, "case-sc", material_names=["背景"])
        self.assertEqual(len(br["documents"]), 1)
        self.assertEqual([t["document"] for t in br["targets"]], [0, 0, 0])
        self.assertEqual(len(br["materials"]), 1)

        # 2) Bucketed local source path in jd_ref validates cleanly
        ev = screening.record(
            self.root,
            "case-sc",
            {
                "stage": "qualification",
                "actor": "reviewer",
                "items": [
                    {
                        "job_id": "sc-1",
                        "coverage": "complete",
                        "requirements": [
                            {
                                "requirement_id": "major",
                                "requirement_type": "mandatory",
                                "applicability": "applicable",
                                "candidate_status": "confirmed_met",
                                "reason": "计算机专业符合专项说明",
                                "jd_ref": {"kind": "source", "path": supp_rel, "quote": "接受计算机专业应届生"},
                                "fact_ref": {"kind": "material", "name": "背景", "quote": "计算机专业"},
                            }
                        ],
                        "logic": {"op": "AND", "children": [{"ref": "major"}]},
                    },
                    {
                        "job_id": "sc-2",
                        "coverage": "complete",
                        "requirements": [
                            {
                                "requirement_id": "edu",
                                "requirement_type": "mandatory",
                                "applicability": "applicable",
                                "candidate_status": "confirmed_met",
                                "reason": "硕士符合要求",
                                "jd_ref": {"kind": "job", "id": "sc-2", "quote": "硕士及以上学历"},
                                "fact_ref": {"kind": "material", "name": "背景", "quote": "2027届硕士"},
                            }
                        ],
                        "logic": {"op": "AND", "children": [{"ref": "edu"}]},
                    },
                ],
            },
        )
        ev1_id, ev2_id = ev[0]["id"], ev[1]["id"]
        comp = screening.compare(
            self.root,
            "case-sc",
            {
                "actor": "reviewer",
                "reason": "对比同批两岗",
                "groups": {"tier1": ["sc-1", "sc-2"]},
                "assessment_ids": [ev1_id, ev2_id],
            },
        )
        screening.select(self.root, "case-sc", ["sc-1"], "ordered", comparison_id=comp["id"])

        # Verify screening_gates synced in workspace.db
        with index_db._connection(index_db.db_path(self.root)) as conn:
            gate_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT job_id, stage, gate, is_selected FROM screening_gates WHERE case_id='case-sc' ORDER BY job_id"
                )
            ]
        self.assertEqual(
            gate_rows,
            [
                {"job_id": "sc-1", "stage": "qualification", "gate": "PASS", "is_selected": 1},
                {"job_id": "sc-2", "stage": "qualification", "gate": "PASS", "is_selected": 0},
            ],
        )

        # 3) Remove jd_status evidence from sc-1 event to trigger JD-completeness reassessment reason
        case_file = s.path(self.root, "筛选/case-sc/记录.json")
        case_data = s.read_json(case_file)
        case_data["events"][0]["evidence"] = [
            e for e in case_data["events"][0]["evidence"] if "jd_status" not in e.get("ref", {}).get("fields", [])
        ]
        s.atomic(case_file, s.json_bytes(case_data))

        # Verify screening.status does NOT acquire write lock (can run while lock is held)
        with s.lock(self.root):
            with patch.object(s, "lock", side_effect=AssertionError("status must not acquire lock")):
                st = screening.status(self.root, "case-sc")
        ov = jobs.overview(self.root, "sc-1")

        expected_msg = "stored qualification lacks program JD-completeness evidence; targeted reassessment required"
        st_reasons = st["events"][0]["needs_review"]
        ov_reasons = ov["screening"][0]["latest_stages"]["qualification"]["needs_review"]
        self.assertEqual(st_reasons, ov_reasons)
        self.assertTrue(any(r.get("reason") == expected_msg for r in ov_reasons))
        # Comparison and selection invalidation also match between status and overview
        self.assertEqual(st["comparisons"][0]["needs_review"], ov["screening"][0]["comparisons"][0]["needs_review"])
        self.assertEqual(st["selections"][0]["needs_review"], ov["screening"][0]["selections"][0]["needs_review"])

    def test_5_legacy_source_records_reads_from_index_db_without_file_scan(self):
        index_db.ensure_index(self.root)
        local_dir = self.root / "09_岗位池/历史批次A"
        local_dir.mkdir(parents=True, exist_ok=True)
        (local_dir / "a.md").write_text("历史原件A", encoding="utf-8")
        (local_dir / "b.md").write_text("历史原件B", encoding="utf-8")

        reg_rows = legacy.register_local(
            self.root,
            [{"path": str(local_dir), "id": "mig-1", "role": "legacy-batches"}],
        )
        self.assertEqual(len(reg_rows), 2)

        ext_dir = self.tmp_path / "ext_originals"
        ext_dir.mkdir(parents=True, exist_ok=True)
        (ext_dir / "c.md").write_text("外部原件C", encoding="utf-8")
        imp_rows = legacy.import_legacy(
            self.root,
            [{"path": str(ext_dir), "id": "mig-2", "role": "legacy-archive"}],
        )
        self.assertEqual(len(imp_rows), 1)

        # When workspace.db exists, source_records queries SQLite without calling s.read_json on relation files
        with patch.object(s, "read_json", side_effect=AssertionError("should read from index_db, not JSON files")):
            all_sources = legacy.source_records(self.root)
            mig1_sources = legacy.source_records(self.root, legacy_id="mig-1", mode="in-place")
            mig2_sources = legacy.source_records(self.root, legacy_id="mig-2")

        self.assertEqual(len(all_sources), 3)
        self.assertEqual(len(mig1_sources), 2)
        self.assertEqual(len(mig2_sources), 1)
        for row in all_sources:
            for key in ("path", "legacy_id", "role", "mode", "id", "identity", "original"):
                self.assertIn(key, row)
            self.assertNotIn("::", str(row["identity"]))

    def test_6_render_single_transaction_commit_and_binding_parity(self):
        self._init_primary_materials()
        index_db.ensure_index(self.root)
        jd = self.tmp_path / "jd_render.md"
        jd.write_text("渲染测试岗位全文JD。", encoding="utf-8")
        jobs.import_job(self.root, "render-job", jd, {"company": "庚公司", "job_title": "前端", "jd_status": "全文"})
        tasks.create_task(self.root, "task-render", "render-job", "author1")

        html_file = self.tmp_path / "imported.html"
        html_file.write_text(
            "<html><head><style>"
            "@font-face{font-family:f1;src:url(data:font/ttf;base64,AAAA);}"
            "@font-face{font-family:f2;src:url(data:font/ttf;base64,BBBB);}"
            "body{margin:0}"
            "</style></head><body><div>测试简历正文</div></body></html>",
            encoding="utf-8",
        )
        rev = tasks.import_artifact(self.root, "task-render", html_file, "author1", "resume", [])["revision"]
        folder, _ = tasks.get_revision(self.root, "task-render", rev)

        def fake_backend(target_folder, stage, chrome=None):
            if stage == "html":
                (target_folder / "html_dom.json").write_bytes(
                    s.json_bytes(
                        {
                            "overflow": False,
                            "clipping": False,
                            "bodyHeight": 700,
                            "page": {"printArea": {"height": 800}},
                            "printPagination": {"pages": 1},
                            "images": [],
                            "fonts": [],
                            "text": "测试简历正文",
                            "visibleText": "测试简历正文",
                            "nodes": [{"text": "测试简历正文"}],
                        }
                    )
                )
                (target_folder / "html_preview.png").write_bytes(b"PNG_HTML")
            else:
                (target_folder / "pdf_dom.json").write_bytes(
                    s.json_bytes(
                        {
                            "overflow": False,
                            "clipping": False,
                            "bodyHeight": 700,
                            "page": {"printArea": {"height": 800}},
                            "images": [],
                            "fonts": [],
                            "text": "测试简历正文",
                            "visibleText": "测试简历正文",
                            "nodes": [{"text": "测试简历正文"}],
                        }
                    )
                )
                doc = pymupdf.open()
                page = doc.new_page(width=595.28, height=841.89)
                page.insert_text((72, 72), "测试简历正文", fontname="china-s")
                doc.save(target_folder / "resume.pdf")
                doc.close()

        with (
            patch.object(render, "_backend", side_effect=fake_backend),
            patch.object(render, "validate_font_names"),
            patch.object(render, "font_failures", return_value=[]),
            patch.object(render.p, "pdf_font_identity_failures", return_value=[]),
            patch.object(
                render,
                "_check_dom",
                side_effect=lambda f, dom, exp: {
                    "failures": [],
                    "font_names": {400: "TestFont-W04", 500: "TestFont-W05"},
                    "scope": "technical",
                },
            ),
            patch("pymupdf.Font", return_value=type("FakeFont", (), {"name": "TestFont"})()),
            patch.object(s, "commit", wraps=s.commit) as mocked_commit,
        ):
            html_res = render.render_html(self.root, "task-render", rev)
            self.assertEqual(mocked_commit.call_count, 1)
            committed_html_keys = set(mocked_commit.call_args_list[0].args[1].keys())
            rev_rel = tasks.revision_path("task-render", rev)
            self.assertEqual(
                committed_html_keys,
                {f"{rev_rel}/html_check.json", f"{rev_rel}/html_binding.json"},
            )
            self.assertEqual(html_res["binding"], render.binding(self.root, "task-render", rev))
            self.assertEqual(
                s.read_json(folder / "html_binding.json"),
                render.binding(self.root, "task-render", rev),
            )

            pdf_res = render.render_pdf(self.root, "task-render", rev)
            self.assertEqual(mocked_commit.call_count, 2)
            committed_pdf_keys = set(mocked_commit.call_args_list[1].args[1].keys())
            self.assertEqual(
                committed_pdf_keys,
                {
                    f"{rev_rel}/pdf_text.txt",
                    f"{rev_rel}/pdf_check.json",
                    f"{rev_rel}/pdf_binding.json",
                },
            )
            self.assertEqual(pdf_res["binding"], render.binding(self.root, "task-render", rev, pdf=True))
            self.assertEqual(
                s.read_json(folder / "pdf_binding.json"),
                render.binding(self.root, "task-render", rev, pdf=True),
            )


if __name__ == "__main__":
    unittest.main()
