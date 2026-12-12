"""第 2 批（1.3 交付清理 & 4.2 多平台网申材料恢复闭环）测试。"""
import tempfile
import unittest
from pathlib import Path

from resume_workflow import delivery, jobs, materials, records, recovery, render, storage as s, tasks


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


def _write_deliverable_revision(root: Path, task_id: str, job_id: str, author="author1", reviewer="reviewer2"):
    jd = root.parent / f"{job_id}_jd.md"
    jd.write_text("正式岗位全文JD：负责产品运营。", encoding="utf-8")
    jobs.import_job(root, job_id, jd, {"jd_status": "全文"})
    tasks.create_task(root, task_id, job_id, author)

    html_src = root.parent / f"{task_id}.html"
    html_src.write_text(
        "<!doctype html><html><head><meta charset='utf-8'></head><body><div>测试成品页</div></body></html>",
        encoding="utf-8",
    )
    imported = tasks.import_artifact(root, task_id, html_src, author, "resume", [])
    rev = imported["revision"]
    folder, _ = tasks.get_revision(root, task_id, rev)

    # 写入真实技术检查占位文件与绑定摘要（不依赖启动浏览器）
    (folder / "html_dom.json").write_text('{"visibleText":"测试成品页","overflow":false,"printPagination":{"pages":1,"pageSizesPt":[[0,0,595.28,841.89]]}}', encoding="utf-8")
    (folder / "html_preview.png").write_bytes(b"PNGDATA")
    (folder / "html_check.json").write_text('{"failures":[]}', encoding="utf-8")
    html_binding = render.binding(root, task_id, rev, pdf=False)
    (folder / "html_binding.json").write_bytes(s.json_bytes(html_binding))

    (folder / "resume.pdf").write_bytes(b"%PDF-1.4\n%fake\n")
    (folder / "pdf_dom.json").write_text('{"visibleText":"测试成品页"}', encoding="utf-8")
    (folder / "pdf_preview.png").write_bytes(b"PNGPDF")
    (folder / "pdf_check.json").write_text('{"failures":[],"pages":1}', encoding="utf-8")
    pdf_binding = render.binding(root, task_id, rev, pdf=True)
    (folder / "pdf_binding.json").write_bytes(s.json_bytes(pdf_binding))

    rpt = root.parent / f"{task_id}_review.md"
    rpt.write_text("# 独立审查报告\n通过。\n", encoding="utf-8")
    delivery.record_review(root, task_id, rev, {
        "kind": "content-page",
        "reviewer": reviewer,
        "status": "accepted",
        "findings": [],
        "binding": html_binding,
        "report_file": str(rpt),
    })
    delivery.record_review(root, task_id, rev, {
        "kind": "pdf",
        "reviewer": reviewer,
        "status": "accepted",
        "findings": [],
        "binding": pdf_binding,
        "report_file": str(rpt),
    })
    return folder, rev


class Batch2DeliveryAndRecoveryTest(unittest.TestCase):
    def test_deliver_excludes_dmp_and_temp_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            root.mkdir(parents=True)
            folder, rev = _write_deliverable_revision(root, "task-del", "job-del")

            # 在版本目录注入崩溃转储和临时文件
            (folder / "chrome_crash.dmp").write_bytes(b"MINIDUMP")
            (folder / ".temp_cache.tmp").write_bytes(b"TEMP")
            (folder / "Crashpad" / "reports").mkdir(parents=True)
            (folder / "Crashpad" / "reports" / "c1.dmp").write_bytes(b"DMP2")

            delivered = delivery.deliver(root, "task-del", rev)
            deliv_dir = s.path(root, delivered["path"])
            self.assertTrue((deliv_dir / "登记.json").is_file())
            self.assertTrue((deliv_dir / "resume.pdf").is_file())
            self.assertFalse((deliv_dir / "chrome_crash.dmp").exists())
            self.assertFalse((deliv_dir / ".temp_cache.tmp").exists())
            self.assertFalse((deliv_dir / "Crashpad").exists())

    def test_application_materials_checkpoint_restore_and_missing_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data_src"
            root.mkdir(parents=True)

            # 准备统一目录下的 Moka + 北森 + HotJob 跨会话本地报告
            moka_rpt = root / "网申材料/app-multi/moka/report.json"
            beisen_rpt = root / "网申材料/app-multi/beisen-review.json"
            hotjob_rpt = root / "网申材料/app-multi/hotjob-readback.md"
            for p, content in (
                (moka_rpt, '{"ok":true}'),
                (beisen_rpt, '{"status":"核对通过"}'),
                (hotjob_rpt, '# HotJob 正文已留存\n'),
            ):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")

            created = _write_historical_record(root, "app-multi", {
                "kind": "application",
                "actor": "applicant",
                "data": {
                    "state": "draft_saved",
                    "company": "示例集团",
                    "platform": "Moka/北森/HotJob",
                    "body_retained": True,
                    "report_path": "网申材料/app-multi/moka/report.json",
                    "reports": [
                        "网申材料/app-multi/moka/report.json",
                        "网申材料/app-multi/beisen-review.json",
                        "网申材料/app-multi/hotjob-readback.md",
                    ],
                },
            })
            interp = created["interpreted"]
            self.assertEqual(interp["stages"]["attachment_readback"], "附件留存待核")
            self.assertEqual(interp["stages"]["body_readback"], "已回读确认")
            self.assertEqual(len(interp["retention"]["report_paths"]), 3)

            # checkpoint + restore 到全新隔离目录
            ckpt = tmp_path / "ckpt_1"
            ckpt_res = recovery.checkpoint(root, ckpt)
            self.assertEqual(len(ckpt_res["application_reports"]), 3)

            restored_root = tmp_path / "data_restored"
            restored_root.mkdir()
            recovery.restore(ckpt, restored_root)

            opened = records.show(restored_root, "app-multi")
            self.assertTrue(opened["interpreted"]["retention"]["report_files_ok"])
            self.assertEqual(opened["interpreted"]["retention"]["missing_reports"], [])

            # 恢复后可打开报告并追加跟进
            self.assertTrue(s.path(restored_root, opened["interpreted"]["retention"]["report_path"]).is_file())
            fu = _write_historical_record(restored_root, "fu-1", {
                "kind": "followup",
                "actor": "applicant",
                "data": {"application_id": "app-multi", "note": "已重开核验，补传附件"},
            })
            self.assertEqual(fu["kind"], "followup")

            # 删除恢复目录中的报告文件 -> record open 与 checkpoint 均报具体缺失
            s.path(restored_root, "网申材料/app-multi/beisen-review.json").unlink()
            opened_missing = records.show(restored_root, "app-multi")
            self.assertFalse(opened_missing["interpreted"]["retention"]["report_files_ok"])
            self.assertEqual(
                opened_missing["interpreted"]["retention"]["missing_reports"],
                ["网申材料/app-multi/beisen-review.json"],
            )
            with self.assertRaises(FileNotFoundError) as ctx_ckpt:
                recovery.checkpoint(restored_root, tmp_path / "ckpt_missing")
            self.assertIn("beisen-review.json", str(ctx_ckpt.exception))

            # 1) 若 checkpoint payload 内报告被删除而计数未改，restore 在计数核验阶段即拦截
            (ckpt / "data/网申材料/app-multi/hotjob-readback.md").unlink()
            with self.assertRaises(ValueError) as ctx_incomplete:
                recovery.restore(ckpt, tmp_path / "data_restored_2")
            self.assertIn("incomplete", str(ctx_incomplete.exception))

            # 2) 若构造声明缺少该报告文件的非完备/手工删减 checkpoint（匹配字节计数但缺少 application_reports 声明路径），
            # restore_checkpoint 在写入前同样按路径缺失拦截并列出缺失文件
            desc = s.read_json(ckpt / ".checkpoint.json")
            data_files = [p for p in (ckpt / "data").rglob("*") if p.is_file()]
            desc["files"] = len(data_files)
            desc["bytes"] = sum(p.stat().st_size for p in data_files)
            (ckpt / ".checkpoint.json").write_bytes(s.json_bytes(desc))
            with self.assertRaises(ValueError) as ctx_res:
                recovery.restore(ckpt, tmp_path / "data_restored_3")
            self.assertIn("hotjob-readback.md", str(ctx_res.exception))


if __name__ == "__main__":
    unittest.main()
