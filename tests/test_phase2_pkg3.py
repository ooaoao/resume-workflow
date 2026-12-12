"""二期·包 3 测试：资产池去重、旧版兼容瘦身、背景经历级精准复核与网申直填清单派生。"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from resume_workflow import assets, cli, delivery, doctor, jobs, materials, recovery, render, storage as s, tasks


SAMPLE_BACKGROUND = """# 测试候选人｜背景素材库

## 一、基本信息

| 字段 | 内容 |
| --- | --- |
| 姓名 | 测试候选人 |
| 出生日期 | [示例出生日期] |
| 手机 | [示例电话] |
| 邮箱 | demo@example.invalid |
| 身份证号 | [示例证件号] |
| 通信地址 | [示例地址] |

## 二、教育经历

### 2.1 澄页演练学院｜统计学｜硕士

**2020.09 - 2023.06（预计）｜普通统招、全日制**

- 完成样本分类课程。

### 2.2 星屿演练学院｜信息管理｜本科

**2016.09 - 2020.06｜普通统招、全日制**

- 专业排名靠前。

## 三、实习与工作经历

### 3.1 星屿样例工作室

**2022.06 - 2022.07｜表单核对员｜示例城甲**

- 核对 12 份练习表并统一列名。

### 3.2 澄页演练站

**2021.07 - 2021.08｜整理实习生｜示例城乙**

- 整理 7 组示例卡片。

## 五、校园经历

### 5.4 校园拼图社 {#puzzle}

**2020.10 - 2021.10｜小组成员**

- 参加校级拼图比赛获二等奖。

## 七、奖项荣誉

| 奖项 | 级别 | 时间 | 主办 | 角色 |
| --- | --- | --- | --- | --- |
| 示例协作奖 | 省级 | 2022.05 | 演练组 | 成员 |
| 示例制作奖 | 校级 | 2021.11 | 演练中心 | 个人 |

## 八、证书与技能

### 8.1 证书

| 证书 | 成绩 / 等级 | 时间 |
| --- | --- | --- |
| 示例课程测验 | 合格 | 2021.02 |

## 九、个人兴趣

- 喜欢制作纸模型。
"""


def _base_spec(resources, materials_list=None, material_entries=None):
    spec = {
        'materials': materials_list if materials_list is not None else ['背景'],
        'sources': [],
        'content': {
            'title': '测试简历',
            'name': '测试候选人',
            'alias': 'test',
            'role': '产品运营',
            'contact': '[示例电话]',
            'metrics': [['12 份', '练习表'], ['7 组', '整理']],
            'summary': '测试简介内容。',
            'sections': [
                {
                    'title': '实习经历',
                    'projects': [
                        {
                            'name': '星屿样例工作室',
                            'form': 'Full',
                            'rows': [['成果', '核对 12 份练习表。']],
                        }
                    ],
                }
            ],
            'skills': [['工具', 'Excel 透视表']],
            'resources': dict(resources),
            'resource_purpose': 'personal',
        },
        'config': {'preset': 'STANDARD', 'values': {}},
        'education': [],
        'selection_notes': '测试选材',
    }
    if material_entries is not None:
        spec['material_entries'] = material_entries
    return spec


def _attach_fake_rendered_work(root: Path, task_id: str, rev: str, author='author1', reviewer='reviewer2'):
    folder, _ = tasks.get_revision(root, task_id, rev)
    (folder / 'resume.html').write_text(
        '<!doctype html><html><head><meta charset="utf-8"></head><body><div>测试成品</div></body></html>',
        encoding='utf-8',
    )
    (folder / 'html_dom.json').write_text('{"visibleText":"测试成品","overflow":false,"printPagination":{"pages":1,"pageSizesPt":[[0,0,595.28,841.89]]}}', encoding='utf-8')
    (folder / 'html_preview.png').write_bytes(b'HTMLPNG')
    (folder / 'html_check.json').write_text('{"failures":[]}', encoding='utf-8')
    html_binding = render.binding(root, task_id, rev, pdf=False)
    (folder / 'html_binding.json').write_bytes(s.json_bytes(html_binding))

    (folder / 'resume.pdf').write_bytes(b'%PDF-1.4\n%fake\n')
    (folder / 'pdf_dom.json').write_text('{"visibleText":"测试成品"}', encoding='utf-8')
    (folder / 'pdf_preview.png').write_bytes(b'PDFPNG')
    (folder / 'pdf_check.json').write_text('{"failures":[],"pages":1}', encoding='utf-8')
    pdf_binding = render.binding(root, task_id, rev, pdf=True)
    (folder / 'pdf_binding.json').write_bytes(s.json_bytes(pdf_binding))

    rpt = root.parent / f'{task_id}_{rev}_review.md'
    rpt.write_text('# 独立审查报告\n通过。\n', encoding='utf-8')
    delivery.record_review(
        root, task_id, rev,
        {
            'kind': 'content-page',
            'reviewer': reviewer,
            'status': 'accepted',
            'findings': [],
            'binding': html_binding,
            'report_file': str(rpt),
        },
    )
    delivery.record_review(
        root, task_id, rev,
        {
            'kind': 'pdf',
            'reviewer': reviewer,
            'status': 'accepted',
            'findings': [],
            'binding': pdf_binding,
            'report_file': str(rpt),
        },
    )
    return folder, html_binding, pdf_binding


class Phase2Package3Test(unittest.TestCase):
    def test_asset_pool_dedup_binding_delivery_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / 'data'
            root.mkdir(parents=True)
            materials.initialize(root, '背景', SAMPLE_BACKGROUND)

            asset_src = tmp_path / 'src_assets'
            asset_src.mkdir()
            w04 = asset_src / 'w04.ttf'
            w05 = asset_src / 'w05.ttf'
            photo = asset_src / 'photo.jpg'
            w04.write_bytes(b'FONT-W04-PAYLOAD-' * 64)
            w05.write_bytes(b'FONT-W05-PAYLOAD-' * 64)
            photo.write_bytes(b'\xff\xd8\xff\xe0PHOTO-PAYLOAD' * 32)
            raw_res = {'font_w04': str(w04), 'font_w05': str(w05), 'photo': str(photo)}

            jd = tmp_path / 'jd.md'
            jd.write_text('全文JD：产品运营岗位。', encoding='utf-8')
            jobs.import_job(root, 'job-pool', jd, {'jd_status': '全文'})

            tasks.create_task(root, 'task-pool-1', 'job-pool', 'author1')
            tasks.create_task(root, 'task-pool-2', 'job-pool', 'author1')

            rev_id = None
            prev = None
            for idx in range(3):
                spec = _base_spec(raw_res)
                if prev is not None:
                    spec['base_revision'] = prev
                res = tasks.save_revision(root, 'task-pool-1', spec, 'author1')
                rev_id = res['revision']
                prev = rev_id
                folder, _ = tasks.get_revision(root, 'task-pool-1', rev_id)
                self.assertFalse((folder / '资源').exists())

            # 第二个任务使用完全相同的一组文件
            res2 = tasks.save_revision(root, 'task-pool-2', _base_spec(raw_res), 'author1')
            self.assertTrue(res2['revision'])

            pool_files = sorted(p for p in (root / '资产池').iterdir() if p.is_file())
            self.assertEqual(len(pool_files), 3)

            exported = tasks.export_spec(root, 'task-pool-1', rev_id)
            for key in ('font_w04', 'font_w05', 'photo'):
                self.assertTrue(assets.is_pool_path(exported['content']['resources'][key]))

            inp = tasks.inputs(root, 'task-pool-1', revision=rev_id, reuse='layout')
            for key in ('font_w04', 'font_w05', 'photo'):
                self.assertTrue(assets.is_pool_path(inp['history']['resources'][key]))

            # 绑定、交付与防篡改校验
            folder, html_binding, pdf_binding = _attach_fake_rendered_work(root, 'task-pool-1', rev_id)
            pool_keys = [k for k in pdf_binding['files'] if assets.is_pool_path(k)]
            self.assertEqual(len(pool_keys), 3)

            delivered = delivery.deliver(root, 'task-pool-1', rev_id)
            deliv_dir = s.path(root, delivered['path'])
            self.assertFalse((deliv_dir / '资产池').exists())
            self.assertFalse((deliv_dir / '资源').exists())

            # checkpoint + restore 完整往返包含 资产池/
            ckpt = tmp_path / 'ckpt'
            recovery.checkpoint(root, ckpt)
            restored = tmp_path / 'restored'
            restored.mkdir()
            recovery.restore_checkpoint(ckpt, restored)
            self.assertEqual(
                sorted(p.name for p in (restored / '资产池').iterdir()),
                sorted(p.name for p in pool_files),
            )

            # 人为篡改资产池中某文件 1 字节 -> binding 改变，review/delivery 检查必须立即拦截
            target_rel = pool_keys[0]
            target_file = s.path(root, target_rel)
            orig_bytes = target_file.read_bytes()
            try:
                target_file.write_bytes(orig_bytes[:-1] + (b'X' if orig_bytes[-1:] != b'X' else b'Y'))
                self.assertNotEqual(render.binding(root, 'task-pool-1', rev_id), html_binding)
                with self.assertRaisesRegex(ValueError, 'review binding changed|locked delivery changed'):
                    delivery.deliver(root, 'task-pool-1', rev_id)
            finally:
                target_file.write_bytes(orig_bytes)

    def test_compact_assets_legacy_compat_and_lock_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / 'data'
            root.mkdir(parents=True)
            materials.initialize(root, '背景', SAMPLE_BACKGROUND)
            jd = tmp_path / 'jd.md'
            jd.write_text('全文JD：测试。', encoding='utf-8')
            jobs.import_job(root, 'job-c', jd, {'jd_status': '全文'})
            tasks.create_task(root, 'task-c', 'job-c', 'author1')

            asset_src = tmp_path / 'assets'
            asset_src.mkdir()
            f1 = asset_src / 'w04.ttf'
            f2 = asset_src / 'w05.ttf'
            ph = asset_src / 'photo.jpg'
            f1.write_bytes(b'LEGACY-W04-' * 100)
            f2.write_bytes(b'LEGACY-W05-' * 100)
            ph.write_bytes(b'LEGACY-JPG-' * 50)

            # 模拟两个存量旧版目录（资源留在各自 版本/*/资源/）
            def _make_legacy_rev(prev_rev):
                spec = _base_spec({'font_w04': str(f1), 'font_w05': str(f2), 'photo': str(ph)})
                if prev_rev:
                    spec['base_revision'] = prev_rev
                r = tasks.save_revision(root, 'task-c', spec, 'author1')['revision']
                rev_dir, _ = tasks.get_revision(root, 'task-c', r)
                res_dir = rev_dir / '资源'
                res_dir.mkdir(exist_ok=True)
                shutil.copy2(f1, res_dir / 'font_w04.ttf')
                shutil.copy2(f2, res_dir / 'font_w05.ttf')
                shutil.copy2(ph, res_dir / 'photo.jpg')
                c = s.read_json(rev_dir / 'content.json')
                c['resources'] = {
                    'font_w04': '资源/font_w04.ttf',
                    'font_w05': '资源/font_w05.ttf',
                    'photo': '资源/photo.jpg',
                }
                (rev_dir / 'content.json').write_bytes(s.json_bytes(c))
                return r, rev_dir

            # 清掉资产池以便模拟纯旧数据根
            rev_draft, dir_draft = _make_legacy_rev(None)
            rev_locked, dir_locked = _make_legacy_rev(rev_draft)
            shutil.rmtree(root / '资产池')

            # 为 rev_locked 写入 html_binding.json（锁定态，绝不能移动其 资源/）
            (dir_locked / 'resume.html').write_text('<html><head></head><body>ok</body></html>', encoding='utf-8')
            (dir_locked / 'html_dom.json').write_text('{}', encoding='utf-8')
            (dir_locked / 'html_preview.png').write_bytes(b'PNG')
            (dir_locked / 'html_check.json').write_text('{"failures":[]}', encoding='utf-8')
            locked_binding = render.binding(root, 'task-c', rev_locked)
            (dir_locked / 'html_binding.json').write_bytes(s.json_bytes(locked_binding))

            # 兼容性检查：export_spec 可读旧版 资源/...
            exp_old = tasks.export_spec(root, 'task-c', rev_draft)
            self.assertTrue(exp_old['content']['resources']['font_w04'].endswith('/资源/font_w04.ttf'))

            # dry-run：应识别 1 个可迁移草稿、1 个锁定版本
            dry = assets.compact_workspace(root, dry_run=True)
            self.assertEqual(dry['migratable_revisions'], 1)
            self.assertEqual(dry['locked_revisions'], 1)
            self.assertGreater(dry['task_resources']['duplicate_bytes'], 0)

            # CLI --apply 执行瘦身
            parsed = cli.parser().parse_args(['--data-root', str(root), 'compact-assets', '--apply'])
            applied = cli.execute(parsed)
            self.assertEqual(applied['migrated_revisions'], 1)
            self.assertGreater(applied['reclaimed_bytes'], 0)
            self.assertEqual(applied['pool']['files'], 3)
            self.assertFalse((dir_draft / '资源').exists())

            # 锁定版本原封不动，签名 100% 保留
            self.assertTrue((dir_locked / '资源' / 'font_w04.ttf').is_file())
            self.assertEqual(render.binding(root, 'task-c', rev_locked), locked_binding)

            # doctor 包含 assets 段且不把冗余算成数据损坏
            diag = doctor.diagnose(root)
            self.assertIn('assets', diag)
            self.assertEqual(diag['assets']['locked_revisions'], 1)
            self.assertTrue(diag['healthy'])

    def test_font_subset_capability_and_safe_fallback(self):
        cap = assets.font_subset_capability()
        self.assertIn('available', cap)
        self.assertIn('backend', cap)
        raw, did = assets.subset_font_bytes(b'not-a-valid-ttf-font', '测试文本 ABC 123')
        self.assertEqual(raw, b'not-a-valid-ttf-font')
        self.assertFalse(did)

    def test_material_entries_anchored_review_and_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / 'data'
            root.mkdir(parents=True)
            mat0 = materials.initialize(root, '背景', SAMPLE_BACKGROUND)
            entries = materials.parse_entries(SAMPLE_BACKGROUND)
            self.assertEqual(
                [e['id'] for e in entries],
                ['1', '2.1', '2.2', '3.1', '3.2', 'puzzle', '7', '8.1', '9'],
            )

            cli_entries = cli.execute(cli.parser().parse_args(['--data-root', str(root), 'material', 'entries', '背景']))
            self.assertEqual(cli_entries['count'], 9)

            asset_src = tmp_path / 'assets'
            asset_src.mkdir()
            for name, payload in (('w04.ttf', b'W4'), ('w05.ttf', b'W5'), ('photo.jpg', b'JP')):
                (asset_src / name).write_bytes(payload)
            res_map = {'font_w04': str(asset_src / 'w04.ttf'), 'font_w05': str(asset_src / 'w05.ttf'), 'photo': str(asset_src / 'photo.jpg')}

            jd = tmp_path / 'jd.md'
            jd.write_text('全文JD：产品运营。', encoding='utf-8')
            jobs.import_job(root, 'job-m', jd, {'jd_status': '全文'})

            tasks.create_task(root, 't-prec', 'job-m', 'author1')
            tasks.create_task(root, 't-trad', 'job-m', 'author1')

            # 非法 entry_id 必须拒绝
            with self.assertRaisesRegex(ValueError, 'unknown material entry'):
                tasks.save_revision(root, 't-prec', _base_spec(res_map, material_entries={'背景': ['9.99']}), 'author1')

            rev_prec = tasks.save_revision(
                root, 't-prec', _base_spec(res_map, material_entries={'背景': ['2.1', '3.1']}), 'author1'
            )['revision']
            tasks.save_revision(root, 't-trad', _base_spec(res_map), 'author1')

            exported = tasks.export_spec(root, 't-prec', rev_prec)
            self.assertEqual(exported['material_entries'], {'背景': ['2.1', '3.1']})

            # 场景 1：只修改未绑定的 5.4（#puzzle）与个人兴趣
            bg_v2 = SAMPLE_BACKGROUND.replace(
                '- 参加校级拼图比赛获二等奖。',
                '- 连续两年参加校级拼图比赛获二等奖，并补充拼图记录。',
            )
            mat1 = materials.write_material(root, '背景', mat0['revision'], bg_v2)
            self.assertEqual(mat1['status'], 'saved')

            opened_prec = tasks.open_task(root, 't-prec')
            self.assertEqual(opened_prec['needs_review'], [])
            self.assertEqual(len(opened_prec['ignored_material_updates']), 1)
            self.assertEqual(opened_prec['ignored_material_updates'][0]['reason'], 'bound entries unchanged')

            opened_trad = tasks.open_task(root, 't-trad')
            self.assertEqual(opened_trad['needs_review'], ['背景'])
            trad_detail = opened_trad['needs_review_details'][0]
            self.assertEqual(trad_detail['scope'], 'file')
            self.assertEqual([m['id'] for m in trad_detail['changed_entries']['modified']], ['puzzle'])

            # 场景 2：修改已绑定的 3.1，并删除已绑定的 2.1
            bg_v3 = bg_v2.replace(
                '### 2.1 澄页演练学院｜统计学｜硕士\n\n**2020.09 - 2023.06（预计）｜普通统招、全日制**\n\n- 完成样本分类课程。\n\n',
                '',
            ).replace(
                '- 核对 12 份练习表并统一列名。',
                '- 核对 15 份练习表并统一列名，产出 3 份报告。',
            )
            materials.write_material(root, '背景', mat1['revision'], bg_v3)
            opened_prec_2 = tasks.open_task(root, 't-prec')
            self.assertEqual(opened_prec_2['needs_review'], ['背景'])
            prec_detail = opened_prec_2['needs_review_details'][0]
            self.assertEqual(prec_detail['scope'], 'entries')
            affected_map = {item['id']: item['change'] for item in prec_detail['affected_entries']}
            self.assertEqual(affected_map, {'2.1': 'removed', '3.1': 'modified'})

    def test_checklist_derivation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / 'data'
            root.mkdir(parents=True)
            materials.initialize(root, '背景', SAMPLE_BACKGROUND)

            # 严禁写回主资料目录覆盖正式背景
            with self.assertRaisesRegex(ValueError, 'must not overwrite primary materials'):
                materials.export_application_checklist(root, output=root / '主资料/网申版.md')

            out_file = tmp_path / 'derived' / '网申直填清单.md'
            cli_res = cli.execute(
                cli.parser().parse_args([
                    '--data-root', str(root),
                    'material', 'checklist', '--output', str(out_file),
                ])
            )
            self.assertTrue(out_file.is_file())
            self.assertEqual(cli_res['entry_count'], 9)
            derived_md = out_file.read_text(encoding='utf-8')
            self.assertIn('<!-- DERIVED-ARTIFACT:', derived_md)
            self.assertIn('| 序号 | 奖项 | 级别 | 时间 | 主办 | 角色 |', derived_md)
            self.assertIn('| 1 | 示例协作奖 |', derived_md)
