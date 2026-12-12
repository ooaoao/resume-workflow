"""第 2 批（6.1, 6.2 & 5.1 守卫）：单岗全流程概览、未关联申请补挂与交付体验测试。"""
import tempfile
import unittest
from pathlib import Path

from resume_workflow import delivery, jobs, materials, records, render, screening, storage as s, tasks


def _write_historical_record(root: Path, identity: str, spec: dict):
    row = {
        "id": identity,
        "revision": spec.get("revision", s.uid()),
        "recorded_at": spec.get("recorded_at", "2026-11-18T00:00:00+00:00"),
        "evidence": spec.get("evidence", []),
        **spec,
    }
    s.commit(root, {f"业务记录/{identity}/当前.json": s.json_bytes(row)})
    return records.show(root, identity)


def _make_delivered_rev(root: Path, task_id: str, job_id: str, author="author1", reviewer="reviewer2"):
    html_src = root.parent / f"{task_id}_r1.html"
    html_src.write_text("<html><body><div>已交付第一版</div></body></html>", encoding="utf-8")
    imp = tasks.import_artifact(root, task_id, html_src, author, "resume", [])
    rev = imp["revision"]
    folder, _ = tasks.get_revision(root, task_id, rev)
    (folder / "html_dom.json").write_text('{"visibleText":"已交付第一版","overflow":false,"printPagination":{"pages":1,"pageSizesPt":[[0,0,595.28,841.89]]}}', encoding="utf-8")
    (folder / "html_preview.png").write_bytes(b"PNG1")
    (folder / "html_check.json").write_text('{"failures":[]}', encoding="utf-8")
    hb = render.binding(root, task_id, rev, pdf=False)
    (folder / "html_binding.json").write_bytes(s.json_bytes(hb))
    (folder / "resume.pdf").write_bytes(b"%PDF-1.4\n")
    (folder / "pdf_dom.json").write_text('{"visibleText":"已交付第一版"}', encoding="utf-8")
    (folder / "pdf_preview.png").write_bytes(b"PNG2")
    (folder / "pdf_check.json").write_text('{"failures":[],"pages":1}', encoding="utf-8")
    pb = render.binding(root, task_id, rev, pdf=True)
    (folder / "pdf_binding.json").write_bytes(s.json_bytes(pb))
    rpt = root.parent / f"{task_id}_rev_rpt.md"
    rpt.write_text("# 审件\n通过", encoding="utf-8")
    delivery.record_review(root, task_id, rev, {
        "kind": "content-page", "reviewer": reviewer, "status": "accepted",
        "findings": [], "binding": hb, "report_file": str(rpt),
    })
    delivery.record_review(root, task_id, rev, {
        "kind": "pdf", "reviewer": reviewer, "status": "accepted",
        "findings": [], "binding": pb, "report_file": str(rpt),
    })
    delivery.deliver(root, task_id, rev)
    return rev


class Batch2OverviewAndExperienceTest(unittest.TestCase):
    def test_6_1_five_scenarios_and_unlinked_relink(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            root.mkdir(parents=True)
            materials.initialize(root, "背景", "## 实习\nA公司运营实习。\n")
            materials.initialize(root, "兴趣", "## 兴趣\n品牌策划。\n")
            materials.initialize(root, "偏好", "## 偏好\n广州。\n")

            # 准备两类不同企业（5.1 守卫：安踏、小鹏）+ 场景岗位
            for jid, comp, title in (
                ("anta-sel", "安踏", "电商运营（2027）"),
                ("xp-dev", "小鹏汽车", "旧版交付新版待审岗"),
                ("draft-job", "草稿企业", "草稿回读岗"),
                ("ext-job", "外部直投企业", "无本地简历已投递岗"),
            ):
                jdp = tmp_path / f"{jid}.md"
                jdp.write_text(f"{comp}-{title} 全文JD：要求本科。", encoding="utf-8")
                jobs.import_job(root, jid, jdp, {"company": comp, "job_title": title, "jd_status": "全文"})

            # 1) 已选但未制稿（anta-sel）
            screening.create(root, "case-all", ["anta-sel", "xp-dev", "draft-job", "ext-job"])
            screening.select(root, "case-all", ["anta-sel"], "ordered")
            ov1 = jobs.overview(root, "anta-sel")
            self.assertTrue(ov1["selected"])
            self.assertEqual(ov1["tasks"], [])
            self.assertTrue(any("尚未建立制稿任务" in a for a in ov1["next_actions"]))

            # 2) 旧版已交付而新版待审（xp-dev）
            tasks.create_task(root, "task-xp", "xp-dev", "author1")
            rev1 = _make_delivered_rev(root, "task-xp", "xp-dev")
            html2 = tmp_path / "xp_r2.html"
            html2.write_text("<html><body><div>新版待审草稿</div></body></html>", encoding="utf-8")
            rev2 = tasks.import_artifact(root, "task-xp", html2, "author1", "resume", [])["revision"]
            ov2 = jobs.overview(root, "xp-dev")
            self.assertEqual(ov2["tasks"][0]["current_revision"], rev2)
            self.assertEqual([d["revision"] for d in ov2["tasks"][0]["delivered_revisions"]], [rev1])
            self.assertTrue(any("旧版已交付" in a for a in ov2["next_actions"]))

            # 3) 草稿正文已读回但附件待核（draft-job）
            _write_historical_record(root, "app-draft-only", {
                "kind": "application",
                "actor": "user",
                "data": {
                    "state": "draft_saved",
                    "job_id": "draft-job",
                    "body_retained": True,
                },
            })
            ov3 = jobs.overview(root, "draft-job")
            stages = ov3["applications"][0]["interpreted"]["stages"]
            self.assertEqual(stages["body_readback"], "已回读确认")
            self.assertEqual(stages["attachment_readback"], "附件留存待核")
            self.assertTrue(any("附件留存待核" in a for a in ov3["next_actions"]))

            # 4) 无本地简历任务的已投递记录 + 跟进（ext-job）
            _write_historical_record(root, "app-ext", {
                "kind": "application",
                "actor": "user",
                "data": {"state": "submitted", "submitted_at": "2026-11-18", "job_id": "ext-job"},
            })
            _write_historical_record(root, "fu-ext", {
                "kind": "followup",
                "actor": "user",
                "data": {"job_id": "ext-job", "note": "约一面"},
            })
            ov4 = jobs.overview(root, "ext-job")
            self.assertEqual(ov4["tasks"], [])
            self.assertTrue(ov4["applications"][0]["interpreted"]["submission_confirmed"])
            self.assertEqual(ov4["latest_followup"]["data"]["note"], "约一面")

            # 5) 历史未关联申请 -> --unlinked 列出 -> 补挂 job_id 后 overview 可见
            s.commit(root, {
                "业务记录/hist-unlinked/当前.json": s.json_bytes({
                    "id": "hist-unlinked",
                    "kind": "application",
                    "actor": "legacy",
                    "revision": "r0",
                    "recorded_at": "2026-11-10T00:00:00+00:00",
                    "evidence": [],
                    "data": {"status": "submission_confirmed_date_unknown", "company": "安踏", "job_title": "电商运营（2027）"},
                })
            })
            unlinked = records.list_records(root, kind="application", summary=True, unlinked=True)
            self.assertEqual([u["id"] for u in unlinked], ["hist-unlinked"])
            _write_historical_record(root, "hist-unlinked", {
                "kind": "application",
                "actor": "user",
                "revision": "r1",
                "data": {"state": "submission_confirmed_date_unknown", "job_id": "anta-sel", "company": "安踏", "job_title": "电商运营（2027）"},
            })
            ov1_after = jobs.overview(root, "anta-sel")
            self.assertEqual([a["id"] for a in ov1_after["applications"]], ["hist-unlinked"])
            self.assertEqual(ov1_after["unlinked_applications_count"], 0)

    def test_6_2_delivery_context_and_historical_basis_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            root.mkdir(parents=True)
            mat = materials.initialize(root, "背景", "## 实习\n初版背景内容。\n")
            materials.initialize(root, "兴趣", "## 兴趣\n产品。\n")
            materials.initialize(root, "偏好", "## 偏好\n深圳。\n")
            jdp = tmp_path / "jd.md"
            jdp.write_text("产品岗全文JD。", encoding="utf-8")
            jobs.import_job(root, "job-62", jdp, {"company": "示例", "job_title": "产品", "jd_status": "全文"})
            tasks.create_task(root, "task-62", "job-62", "author1")

            photo = tmp_path / "photo.png"
            font1 = tmp_path / "w04.ttf"
            font2 = tmp_path / "w05.ttf"
            photo.write_bytes(b"IMG")
            font1.write_bytes(b"F1")
            font2.write_bytes(b"F2")

            saved = tasks.save_revision(root, "task-62", {
                "materials": ["背景"],
                "content": {"name": "候选人", "resources": {"font_w04": str(font1), "font_w05": str(font2), "photo": str(photo)}},
                "config": {"font_size": 9.4},
            }, "author1")
            rev1 = saved["revision"]

            # 修改背景事实
            materials.write_material(root, "背景", mat["revision"], "## 实习\n初版背景内容。\n\n## 新增\n补充项目成果。\n")

            inp = tasks.inputs(root, "task-62", revision=rev1, reuse="draft")
            self.assertIn("背景", inp["delivery_context"]["needs_review"])
            self.assertEqual(inp["delivery_context"]["needs_review_details"][0]["kind"], "material")
            self.assertEqual(inp["delivery_context"]["needs_review_details"][0]["captured_revision"], mat["revision"])
            # 显式打开旧版依据仍读回旧内容
            self.assertNotIn("补充项目成果", inp["history"]["basis"]["materials"]["背景"]["text"])
            # 当前资料区返回最新内容
            self.assertIn("补充项目成果", inp["current"]["materials"]["背景"]["text"])


if __name__ == "__main__":
    unittest.main()
