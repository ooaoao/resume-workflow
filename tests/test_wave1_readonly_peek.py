from pathlib import Path
import tempfile
import unittest

from resume_workflow import (
    doctor,
    evidence,
    jobs,
    materials,
    screening,
    storage as s,
    supplements,
    tasks,
    workspace,
)


SAMPLE_BG = (
    "# 个人背景\n\n"
    "## 一、基本信息\n\n"
    "- 姓名：测试用户\n\n"
    "## 二、教育经历\n\n"
    "### 2.1 示例大学｜计算机｜硕士\n\n"
    "- GPA 前 5%\n\n"
    "## 三、实习经历\n\n"
    "### 3.1 示例科技｜产品实习生\n\n"
    "- 负责核心后台改造，效率提升 30%。\n"
)


def _snapshot_tree(root: Path, rel_dirs=("历史/主资料", "索引", ".pending")):
    snap = {}
    for rel_dir in rel_dirs:
        base = root / rel_dir
        if not base.exists():
            snap[rel_dir] = None
            continue
        files = {}
        for p in sorted(base.rglob("*")):
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                st = p.stat()
                files[rel] = (st.st_mtime_ns, p.read_bytes())
        snap[rel_dir] = files
    return snap


def _minimal_task_spec():
    return {
        "materials": ["背景", "兴趣", "偏好"],
        "sources": [],
        "education": [],
        "selection_notes": "选材说明",
        "content": {
            "header": {"name": "测试用户"},
            "sections": [],
        },
        "config": {"theme": "default"},
    }


class TestWave1ReadonlyPeek(unittest.TestCase):
    def _setup_workspace(self, root: Path):
        materials.initialize(root, "背景", SAMPLE_BG)
        materials.initialize(root, "兴趣", "# 兴趣\n\n- AI 产品\n")
        materials.initialize(root, "偏好", "# 偏好\n\n- 一线城市\n")

        jd_path = root / "tmp_jd.md"
        jd_path.write_text("# 产品经理\n\n负责 AI 产品规划与推进。\n", encoding="utf-8")
        jobs.import_job(
            root,
            "job-1",
            jd_path,
            {"company": "示例公司", "job_title": "产品经理", "jd_status": "全文"},
        )
        jd_path.unlink()

        screening.create(root, "case-1", ["job-1"])
        screening.record(
            root,
            "case-1",
            {
                "stage": "matching",
                "actor": "analyst",
                "items": [
                    {
                        "job_id": "job-1",
                        "judgment": {"tier": "A", "reason": "匹配核心后台经验"},
                    }
                ],
            },
        )

        tasks.create_task(root, "task-1", "job-1", "author-1")
        tasks.save_revision(root, "task-1", _minimal_task_spec(), "author-1")

    def test_zero_write_readonly_guarantee(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir(parents=True)
            self._setup_workspace(root)

            # Legacy inline evidence file to exercise compact_workspace(dry_run=True)
            case_file = s.path(root, "筛选/case-1/记录.json")
            case_data = s.read_json(case_file)
            case_data["events"][0]["evidence"] = [
                {
                    "ref": {"kind": "material", "name": "背景"},
                    "value": SAMPLE_BG,
                }
            ]
            s.atomic(case_file, s.json_bytes(case_data))

            # Externally edit 主资料/背景.md on disk WITHOUT calling material read / accept_material
            edited_bg = SAMPLE_BG + "\n- 新增未登记外部修改段落。\n"
            (root / "主资料/背景.md").write_text(edited_bg, encoding="utf-8")

            before_snap = _snapshot_tree(root)

            peeked = materials.peek_material(root, "背景")
            self.assertTrue(peeked["exists"])
            self.assertTrue(peeked["dirty"])
            self.assertIn("新增未登记外部修改段落", peeked["text"])
            self.assertIsNotNone(peeked["revision"])

            hits = materials.search(root, "新增未登记外部修改段落", names=["背景"])
            self.assertEqual(len(hits), 1)

            opened = tasks.open_task(root, "task-1")
            self.assertIn("背景", opened["needs_review"])

            ov = jobs.overview(root, "job-1")
            self.assertTrue(bool(ov["screening"][0]["latest_stages"]["matching"]["needs_review"]))
            self.assertIn("背景", ov["tasks"][0]["needs_review"])

            ws = workspace.show(root)
            self.assertIn("背景", ws["tasks"][0]["needs_review"])

            diag = doctor.diagnose(root)
            self.assertEqual(len(diag["tasks"]["needs_review"]), 1)
            self.assertEqual(diag["tasks"]["needs_review"][0]["id"], "task-1")
            self.assertIn("背景", diag["tasks"]["needs_review"][0]["needs_review"])

            compact_res = evidence.compact_workspace(root, dry_run=True)
            self.assertEqual(compact_res["mode"], "dry-run")
            self.assertEqual(compact_res["files_compacted"], 1)

            after_snap = _snapshot_tree(root)
            self.assertEqual(before_snap, after_snap)

    def test_doctor_survives_pending_transaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir(parents=True)
            self._setup_workspace(root)

            # Externally edit 主资料/背景.md
            (root / "主资料/背景.md").write_text(
                SAMPLE_BG + "\n- 外部编辑但在 pending 事务存在时诊断。\n",
                encoding="utf-8",
            )

            # Create a fake unfinished transaction in .pending/tx-stuck/save.json
            stuck_dir = root / ".pending" / "tx-stuck"
            stuck_dir.mkdir(parents=True)
            (stuck_dir / "save.json").write_text('{"id": "tx-stuck", "files": []}', encoding="utf-8")

            before_snap = _snapshot_tree(root)
            diag = doctor.diagnose(root)
            after_snap = _snapshot_tree(root)

            self.assertEqual(diag["transactions"]["pending"], ["tx-stuck"])
            self.assertFalse(diag["healthy"])
            self.assertEqual(len(diag["tasks"]["needs_review"]), 1)
            self.assertIn("背景", diag["tasks"]["needs_review"][0]["needs_review"])
            self.assertEqual(before_snap, after_snap)

    def test_no_ghost_material_index_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir(parents=True)
            mat0 = materials.initialize(root, "背景", SAMPLE_BG)
            self.assertFalse((root / "索引/资料/背景.json").exists())

            mat1 = materials.read_material(root, "背景")
            self.assertEqual(mat1["revision"], mat0["revision"])
            self.assertFalse((root / "索引/资料/背景.json").exists())

            mat2 = materials.write_material(
                root,
                "背景",
                mat0["revision"],
                SAMPLE_BG + "\n- 正式写入新内容。\n",
            )
            self.assertEqual(mat2["status"], "saved")
            self.assertFalse((root / "索引/资料/背景.json").exists())

            revs = materials.reindex(root, names=["背景"])
            self.assertEqual(revs, [mat2["revision"]])
            self.assertFalse((root / "索引/资料/背景.json").exists())

    def test_supplements_validation_and_legacy_compat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir(parents=True)
            mat0 = materials.initialize(root, "背景", SAMPLE_BG)

            base_spec = {
                "material": "背景",
                "base_revision": mat0["revision"],
                "statement": "补充实习量化指标",
                "confirmed_by": "user",
                "confirmation": "用户确认属实",
            }

            # Missing proposed_text
            with self.assertRaises(ValueError):
                supplements.add(root, "sup-missing", dict(base_spec))

            # Empty / whitespace proposed_text
            with self.assertRaises(ValueError):
                supplements.add(root, "sup-empty", {**base_spec, "proposed_text": "   \n\t  "})

            # proposed_text containing NUL
            with self.assertRaises(ValueError):
                supplements.add(root, "sup-nul", {**base_spec, "proposed_text": "正常文本\x00非法NUL"})

            # Legacy malformed supplement JSON missing proposed_text
            legacy_path = s.path(root, "资料补充/sup-legacy.json")
            legacy_row = {
                **base_spec,
                "id": "sup-legacy",
                "state": "pending",
                "history": [],
                "evidence": [],
            }
            s.atomic(legacy_path, s.json_bytes(legacy_row))

            with self.assertRaises(ValueError):
                supplements.revise(root, "sup-legacy", mat0["revision"], "   ")

            new_text = SAMPLE_BG + "\n- 补充确认后的新事实。\n"
            revised = supplements.revise(root, "sup-legacy", mat0["revision"], new_text)
            self.assertEqual(revised["proposed_text"], new_text)
            self.assertEqual(
                revised["history"],
                [{"base_revision": mat0["revision"], "proposed_text": None}],
            )

            applied = supplements.apply(root, "sup-legacy")
            self.assertEqual(applied["status"], "saved")
            self.assertIn("补充确认后的新事实", applied["text"])


if __name__ == "__main__":
    unittest.main()
