"""第 1 批（1.2 & 2.3）：历史业务记录只读兼容、新旧申请状态统一模型与冲突检测测试。"""
import tempfile
import unittest
from pathlib import Path

from resume_workflow import jobs, records, storage as s, tasks


def _write_historical_record(root: Path, identity: str, spec: dict):
    row = {
        "id": identity,
        "revision": spec.get("revision", s.uid()),
        "recorded_at": spec.get("recorded_at", "2026-11-10T00:00:00+00:00"),
        "evidence": spec.get("evidence", []),
        **spec,
    }
    s.commit(root, {f"业务记录/{identity}/当前.json": s.json_bytes(row)})
    return records.show(root, identity)


class Batch1ApplicationTest(unittest.TestCase):
    def test_v010_prepared_does_not_imply_filling_or_submission(self):
        row = records.interpret_application({'data': {'state': 'prepared'}})
        self.assertFalse(row['conflict'])
        self.assertEqual(row['category'], 'prepared')
        self.assertFalse(row['submission_confirmed'])
        self.assertEqual(row['stages']['filled'], '未确认')
        self.assertEqual(row['stages']['draft_saved'], '未确认')
        self.assertEqual(row['stages']['submitted'], '未提交')

    def _setup_job_and_task(self, tmp_path: Path, task_id="task-1", job_id="job-1"):
        root = tmp_path / "data"
        root.mkdir(parents=True, exist_ok=True)
        jd = tmp_path / f"{job_id}.md"
        jd.write_text("全文JD：需要本科及以上。", encoding="utf-8")
        jobs.import_job(root, job_id, jd, {"jd_status": "全文"})
        tasks.create_task(root, task_id, job_id, "author1")
        return root

    def test_historical_application_linking_stages_and_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._setup_job_and_task(Path(tmp))

            opened1 = tasks.open_task(root, "task-1")
            self.assertEqual(opened1["submitted_application_count"], 0)
            self.assertEqual(opened1["linked_applications"], [])

            draft = _write_historical_record(root, "app-draft", {
                "kind": "application",
                "actor": "user",
                "data": {"state": "draft_saved", "job_id": "job-1", "task_id": "task-1"},
            })
            self.assertEqual(draft["interpreted"]["stages"]["draft_saved"], "已独立暂存")

            sub = _write_historical_record(root, "app-sub-1", {
                "kind": "application",
                "actor": "user",
                "data": {
                    "state": "submitted",
                    "submitted_at": "2026-11-19",
                    "job_id": "job-1",
                    "task_id": "task-1",
                    "body_retained": True,
                    "attachment_retained": "pending_check",
                    "report_path": "网申材料/app-sub-1/report.json",
                },
            })
            # P1-4: 纯 submitted 不捏造已独立暂存
            self.assertEqual(sub["interpreted"]["stages"]["draft_saved"], "未单独记录暂存")
            self.assertEqual(sub["interpreted"]["stages"]["submitted"], "已提交（有日期）")

            opened2 = tasks.open_task(root, "task-1")
            self.assertEqual(opened2["submitted_application_count"], 1)
            self.assertEqual([a["id"] for a in opened2["linked_applications"]], ["app-draft", "app-sub-1"])
            sub_item = next(a for a in opened2["linked_applications"] if a["id"] == "app-sub-1")
            self.assertEqual(sub_item["interpreted"]["submitted_at"], "2026-11-19")
            self.assertEqual(sub_item["interpreted"]["retention"]["attachment_retained"], "pending_check")

            indep = _write_historical_record(root, "app-independent", {
                "kind": "application",
                "actor": "user",
                "data": {"state": "submission_confirmed_date_unknown", "company": "独立公司", "submitted_at": None},
            })
            self.assertEqual(indep["interpreted"]["category"], "submitted_date_unknown")
            self.assertTrue(indep["interpreted"]["submission_confirmed"])
            self.assertFalse(indep["interpreted"]["has_submitted_date"])
            self.assertEqual(indep["interpreted"]["stages"]["draft_saved"], "未单独记录暂存")

            bundle = records.job_records_bundle(root, "job-1", task_ids=["task-1"])
            self.assertEqual([a["id"] for a in bundle["applications"]], ["app-draft", "app-sub-1"])
            self.assertEqual(bundle["unlinked_applications_count"], 1)
            by_task = records.applications_by_task(root)
            self.assertEqual([a["id"] for a in by_task["task-1"]], ["app-draft", "app-sub-1"])

    def test_canonical_validation_legacy_compatibility_and_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._setup_job_and_task(Path(tmp))

            # submitted 缺日期 与 date_unknown 带日期 在只读解释时准确标记冲突
            nodate = records.interpret_application({
                "id": "bad-nodate",
                "kind": "application",
                "data": {"state": "submitted"},
            })
            self.assertTrue(nodate["conflict"])
            self.assertIn("missing actual submitted_at", nodate["conflict_reason"])

            hasdate = records.interpret_application({
                "id": "bad-hasdate",
                "kind": "application",
                "data": {"state": "submission_confirmed_date_unknown", "submitted_at": "2026-11-19"},
            })
            self.assertTrue(hasdate["conflict"])
            self.assertIn("conflicts with non-empty submitted_at", hasdate["conflict_reason"])

            # 注入两条历史记录：1) 仅旧 status='submitted'；2) state/status 冲突样本
            s.commit(root, {
                "业务记录/legacy-app/当前.json": s.json_bytes({
                    "id": "legacy-app",
                    "kind": "application",
                    "actor": "legacy",
                    "revision": "rev1",
                    "recorded_at": "2026-11-10T00:00:00+00:00",
                    "evidence": [],
                    "data": {"status": "submitted", "submitted_at": "2026-11-10", "task_id": "task-1"},
                }),
                "业务记录/conflict-app/当前.json": s.json_bytes({
                    "id": "conflict-app",
                    "kind": "application",
                    "actor": "legacy",
                    "revision": "rev1",
                    "recorded_at": "2026-11-10T00:00:00+00:00",
                    "evidence": [],
                    "data": {"state": "draft_saved", "status": "submitted", "submitted_at": "2026-11-10"},
                }),
            })

            # 历史双源兼容：即使任务未写 application_ids 也能聚合并去重计数
            t_open = tasks.open_task(root, "task-1")
            self.assertEqual(t_open["submitted_application_count"], 1)
            self.assertEqual(t_open["linked_applications"][0]["id"], "legacy-app")
            self.assertEqual(t_open["linked_applications"][0]["interpreted"]["category"], "submitted_with_date")

            # 冲突样本明确标注 conflict=True 与待核原因
            c_show = records.show(root, "conflict-app")
            self.assertTrue(c_show["interpreted"]["conflict"])
            self.assertEqual(c_show["interpreted"]["category"], "conflict")
            self.assertIn("conflicting", c_show["interpreted"]["conflict_reason"])
            self.assertEqual(records.load_record(root, "legacy-app")["id"], "legacy-app")


if __name__ == "__main__":
    unittest.main()
