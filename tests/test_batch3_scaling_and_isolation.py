"""第 3 批（3.2 后半段 & 5.2 两根隔离）：大筛选案独立事件追加、中断恢复与多数据根隔离测试。"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from resume_workflow import jobs, materials, screening, storage as s, tasks, workspace


class Batch3ScalingAndIsolationTest(unittest.TestCase):
    def test_large_screening_case_split_events_append_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            root.mkdir(parents=True)

            jd1 = tmp_path / "j1.md"
            jd1.write_text("岗位1原文：产品经理。", encoding="utf-8")
            jd2 = tmp_path / "j2.md"
            jd2.write_text("岗位2原文：品牌运营。", encoding="utf-8")
            jobs.import_job(root, "j1", jd1, {"jd_status": "全文"})
            jobs.import_job(root, "j2", jd2, {"jd_status": "全文"})

            screening.create(root, "big-case", ["j1", "j2"])
            initial = screening.record(root, "big-case", {
                "stage": "matching",
                "actor": "analyst1",
                "items": [{"job_id": "j1", "judgment": {"tier": "A", "reason": "初筛匹配"}}],
            })
            old_comp = screening.compare(root, "big-case", {
                "actor": "analyst1",
                "reason": "初始对比",
                "groups": {"recommended": ["j1"], "alternatives": ["j2"]},
                "assessment_ids": [initial[0]["id"]],
            })

            base_file = s.path(root, "筛选/big-case/记录.json")
            base_bytes_before = base_file.read_bytes()

            # 降低拆事件阈值以触发独立事件文件追加
            with mock.patch.object(screening, "SPLIT_EVENT_THRESHOLD_BYTES", 1):
                added = screening.record(root, "big-case", {
                    "stage": "deep",
                    "actor": "analyst2",
                    "items": [{"job_id": "j2", "judgment": {"tier": "S", "reason": "独立事件深审"}}],
                })
                # 1) 旧 记录.json 一字节未改
                self.assertEqual(base_file.read_bytes(), base_bytes_before)

                # 2) 事件目录恰好生成 1 个文件
                event_files = list(s.path(root, "筛选/big-case/事件").glob("*.json"))
                self.assertEqual(len(event_files), 1)

                # 3) load 与 status 完整透明聚合，无重复事件
                loaded = screening.load(root, "big-case")
                self.assertEqual([e["id"] for e in loaded["events"]], [initial[0]["id"], added[0]["id"]])

                # 4) 基于拆出事件新建 compare 与 select：仍不把拆出事件写回 记录.json
                new_comp = screening.compare(root, "big-case", {
                    "actor": "analyst2",
                    "reason": "引用拆出事件的对比",
                    "groups": {"recommended": ["j2"], "alternatives": ["j1"]},
                    "assessment_ids": [added[0]["id"]],
                })
                screening.select(root, "big-case", ["j2"], "ordered", comparison_id=new_comp["id"])
                loaded_after = screening.load(root, "big-case")
                self.assertEqual(len(loaded_after["events"]), 2)
                self.assertEqual(len(s.read_json(base_file)["events"]), 1)

            # 5) 修改 j1 JD 后，旧判断及引用它的旧比较仍能提示复核
            old_j1 = jobs.open_job(root, "j1")
            jobs.update(root, "j1", {
                "base": old_j1,
                "base_jd": "岗位1原文：产品经理。",
                "jd_text": "岗位1原文：改为高级AI产品经理。",
                "actor": "updater",
                "reason": "验证拆事件后依赖传播",
            })
            st = screening.status(root, "big-case")
            ev_map = {e["id"]: e for e in st["events"]}
            comp_map = {c["id"]: c for c in st["comparisons"]}
            self.assertTrue(bool(ev_map[initial[0]["id"]]["needs_review"]))
            self.assertEqual(ev_map[added[0]["id"]]["needs_review"], [])
            self.assertTrue(bool(comp_map[old_comp["id"]]["needs_review"]))
            self.assertEqual(comp_map[new_comp["id"]]["needs_review"], [])

    def test_split_event_pending_resume_appears_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "data"
            root.mkdir(parents=True)
            jd = tmp_path / "j1.md"
            jd.write_text("岗位1全文JD。", encoding="utf-8")
            jobs.import_job(root, "j1", jd, {"jd_status": "全文"})
            screening.create(root, "res-case", ["j1"])
            base_file = s.path(root, "筛选/res-case/记录.json")
            base_before = base_file.read_bytes()

            # 用 storage.prepare 在 .pending 模拟一次独立事件写入挂起
            event_id = "ev-resumed-1"
            rel = "筛选/res-case/事件/20261119T120000000000Z-deadbeef.json"
            payload = {
                "format": "screening-event-batch/1",
                "case_id": "res-case",
                "events": [{
                    "id": event_id,
                    "job_id": "j1",
                    "stage": "research",
                    "actor": "tester",
                    "basis": "current",
                    "current_applicability": "authored against cited inputs",
                    "judgment": {"note": "恢复测试"},
                    "evidence": [],
                }],
            }
            with s.lock(root):
                s.prepare(root, {rel: s.json_bytes(payload)})

            # 恢复前尚未看到事件
            self.assertEqual(screening.load(root, "res-case")["events"], [])

            # 调用 storage.resume 接续完成
            res = s.resume(root)
            self.assertEqual(res["conflicts"], [])
            loaded = screening.load(root, "res-case")
            self.assertEqual([e["id"] for e in loaded["events"]], [event_id])
            self.assertEqual(base_file.read_bytes(), base_before)

    def test_two_isolated_data_roots_never_cross_contaminate(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root_a = tmp_path / "root_a"
            root_b = tmp_path / "root_b"
            for r, tag in ((root_a, "A"), (root_b, "B")):
                r.mkdir(parents=True)
                materials.initialize(r, "背景", f"## 候选人{tag}\n仅属于资料根{tag}的经历。\n")
                materials.initialize(r, "兴趣", f"## 兴趣{tag}\n方向{tag}。\n")
                materials.initialize(r, "偏好", f"## 偏好{tag}\n城市{tag}。\n")
                jdp = tmp_path / f"jd_{tag}.md"
                jdp.write_text(f"岗位{tag}全文JD。", encoding="utf-8")
                jobs.import_job(r, f"job-{tag}", jdp, {"company": f"公司{tag}", "job_title": f"岗位{tag}", "jd_status": "全文"})
                tasks.create_task(r, f"task-{tag}", f"job-{tag}", f"author-{tag}")

                photo = tmp_path / f"photo_{tag}.png"
                f1 = tmp_path / f"w04_{tag}.ttf"
                f2 = tmp_path / f"w05_{tag}.ttf"
                photo.write_bytes(f"PHOTO-{tag}".encode())
                f1.write_bytes(f"W04-{tag}".encode())
                f2.write_bytes(f"W05-{tag}".encode())
                tasks.save_revision(r, f"task-{tag}", {
                    "materials": ["背景", "兴趣", "偏好"],
                    "content": {"name": f"候选人{tag}", "resources": {"font_w04": str(f1), "font_w05": str(f2), "photo": str(photo)}},
                    "config": {"tag": tag},
                }, f"author-{tag}")

            ws_a = workspace.show(root_a)
            ws_b = workspace.show(root_b)
            self.assertEqual([t["id"] for t in ws_a["tasks"]], ["task-A"])
            self.assertEqual([t["id"] for t in ws_b["tasks"]], ["task-B"])

            inp_a = tasks.inputs(root_a, "task-A")
            inp_b = tasks.inputs(root_b, "task-B")
            self.assertIn("资料根A", inp_a["current"]["materials"]["背景"]["text"])
            self.assertNotIn("资料根B", inp_a["current"]["materials"]["背景"]["text"])
            self.assertIn("资料根B", inp_b["current"]["materials"]["背景"]["text"])
            self.assertNotIn("资料根A", inp_b["current"]["materials"]["背景"]["text"])

            # 相互查不到对方的岗位与任务
            with self.assertRaises(FileNotFoundError):
                jobs.overview(root_a, "job-B")
            with self.assertRaises(FileNotFoundError):
                jobs.overview(root_b, "job-A")


if __name__ == "__main__":
    unittest.main()
