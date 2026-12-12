"""开机摘要和快速巡检，使用临时合成工作区。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from resume_workflow import assets, cli, doctor, index_db, jobs, storage, tasks, webcopy, workspace


def run(root, *args):
    return cli.execute(cli.parser().parse_args(['--data-root', str(root), 'workspace', *args]))


def write(root, relative, data):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding='utf-8')


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}


class WorkspaceModesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_open_summary_counts_and_limits(self):
        tmp_path = self.root
        statuses = ('prepared', 'needs_review', 'delivered')
        for number in range(75):
            tid = f't{number:02}'
            write(tmp_path, f'任务/{tid}/任务.json', {
                'id': tid, 'job_title': '测试岗位', 'job_id': None, 'adoption': statuses[number % 3],
                'current_revision': 'r1' if number < 2 else None,
                'updated_at': f'2026-12-01T10:{number // 60:02}:{number % 60:02}Z',
            })
        write(tmp_path, '任务/t00/版本/r1/作品.json', {'material_revisions': {'背景': 'older'}})
        write(tmp_path, '主资料/背景.md', '# 主资料\n\n### 1.1 合成项目\n合成素材。\n')
        write(tmp_path, webcopy.DEFAULT_WEBCOPY_REL, '# 网申素材\n\n### 1.1 合成项目\n合成素材。\n')
        write(tmp_path, '来源保存/source/登记.json', {'tasks': [{'id': 'historical'}]})
        write(tmp_path, '参照/登记.json', [{'name': 'example'}])
        write(tmp_path, '交付/t0/r0/登记.json', {'revision': 'r0'})
        before = snapshot(tmp_path)
        report = run(tmp_path, 'open', '--summary')
        assert report['data_root'] == str(tmp_path)
        assert report['tasks_summary'] == {
            'total': 75, 'by_status': {'prepared': 25, 'needs_review': 24, 'delivered': 25, 'unavailable': 1},
            'needs_review_count': 26,
        }
        assert [r['id'] for r in report['recent_tasks']] == ['t74', 't73', 't72']
        assert [r['id'] for r in report['attention_tasks']] == ['t01', 't73', 't70']
        assert 60 <= len(json.dumps(report, ensure_ascii=False, indent=2).splitlines()) <= 100
        assert report['recent_tasks'][0]['job_title'] == '测试岗位'
        assert not {'tasks', 'deliveries', 'historical_tasks', 'references'} & report.keys()
        assert report['deliveries_count'] == report['historical_tasks_count'] == report['references_count'] == 1
        for name, meta in report['materials'].items():
            assert meta == {'path': str(tmp_path / '主资料' / f'{name}.md'), 'exists': name == '背景'}
        assert report['legacy_roots'] == []
        assert not report['profile_config']['exists'] and not report['personal_guide']['exists']
        assert report['webcopy']['exists'] and report['webcopy']['stale_count'] == 0
        assert 'entries' not in report['webcopy']
        assert before == snapshot(tmp_path)

    def test_open_summary_handles_non_object_manifest(self):
        write(self.root, '任务/损坏/任务.json', [])
        write(self.root, '任务/正常/任务.json', {'current_revision': None, 'adoption': 'prepared'})
        report = run(self.root, 'open', '--summary')
        assert report['tasks_summary'] == {
            'total': 2, 'by_status': {'prepared': 1, 'unavailable': 1}, 'needs_review_count': 1,
        }
        [broken] = report['attention_tasks']
        assert broken['id'] == '损坏' and broken['status'] == 'unavailable'
        assert 'JSON 对象' in broken['error']

    def test_defaults_preserve_detailed_reports(self):
        tmp_path = self.root
        tasks.create_task(tmp_path, 'sample', None, 'fixture', purpose='intermediate')
        opened = run(tmp_path, 'open')
        assert opened == workspace.show(tmp_path, summary=False)
        assert set(opened) == {'tasks', 'references', 'historical_tasks', 'deliveries', 'data_root',
                               'profile_config', 'personal_guide', 'materials', 'legacy_roots'}
        assert isinstance(opened['materials']['背景'], str)
        assert opened['tasks'][0]['delivered_revisions'] == []
        write(tmp_path, '任务/sample/版本/r1/crash.dmp', 'crash')
        deep = run(tmp_path, 'doctor')
        assert deep == doctor.diagnose(tmp_path, fast=False)
        assert 'mode' not in deep and 'pool_bytes' in deep['assets']
        assert deep['tasks']['dmp_bytes'] == 5 and not deep['healthy']

    def test_open_summary_handles_non_object_work(self):
        write(self.root, '任务/损坏/任务.json', {'id': '损坏', 'current_revision': 'r1', 'job_id': None})
        write(self.root, '任务/损坏/版本/r1/作品.json', [])
        write(self.root, '任务/正常/任务.json', {'current_revision': None, 'adoption': 'prepared'})
        report = run(self.root, 'open', '--summary')
        assert report['tasks_summary']['by_status'] == {'prepared': 1, 'unavailable': 1}
        [broken] = report['attention_tasks']
        assert broken == {'id': '损坏', 'status': 'unavailable', 'error': 'invalid work manifest: expected object'}


    def test_fast_index_transactions_and_read_boundaries(self):
        tmp_path = self.root
        write(tmp_path, '岗位/a/岗位.json', {
            'id': 'a', 'jd_status': '全文', 'missing_fields': ['职责'],
            'legacy': {'company': '示例', 'job_title': '分析员'},
        })
        write(tmp_path, '业务记录/app/当前.json', {
            'id': 'app', 'kind': 'application', 'data': {'company': '示例', 'job_title': '分析员'},
        })
        index_db.rebuild(tmp_path)
        write(tmp_path, '任务/t/任务.json', {'id': 't', 'current_revision': 'r1'})
        write(tmp_path, '.pending/p', '')
        write(tmp_path, '.preparing/q', '')
        write(tmp_path, '.restoring', '')
        write(tmp_path, '历史/保存冲突/conflict/result.json', {'id': 'conflict', 'state': 'partial-conflict'})
        before = snapshot(tmp_path)
        original_iterdir = storage.iterdir
        original_read_json = storage.read_json

        def read_non_job_json(path):
            assert Path(path).name != '岗位.json', '快速巡检读取了岗位内容'
            return original_read_json(path)

        def shallow_iterdir(path):
            relative = Path(path).relative_to(tmp_path)
            assert relative.parts[0] not in ('交付', '资产池')
            assert relative.parts[0] != '岗位', '快速巡检调用了通用岗位目录扫描'
            assert relative.parts[0] != '任务' or len(relative.parts) == 1
            return original_iterdir(path)

        self.enterContext(mock.patch.object(storage, 'iterdir', shallow_iterdir))
        self.enterContext(mock.patch.object(storage, 'read_json', read_non_job_json))
        self.enterContext(mock.patch.object(assets, 'compact_workspace', side_effect=AssertionError('运行了资产深检')))
        self.enterContext(mock.patch.object(tasks, 'open_task', side_effect=AssertionError('运行了任务深检')))
        report = run(tmp_path, 'doctor', '--fast', '--suggest-links')
        assert report['mode'] == 'fast' and report['invalid_paths'] == []
        assert report['data_root'] == str(tmp_path) and report['index']['exists']
        asset_report = report['assets']
        assert asset_report['skipped'] and report['legacy_inline_evidence']['record_files'] == 0
        assert {key for key, value in asset_report.items() if value is None} == {
            'pool_files', 'pool_bytes', 'task_resource_bytes', 'task_duplicate_bytes',
            'delivery_resource_bytes', 'delivery_duplicate_bytes', 'html_bytes',
            'migratable_revisions', 'locked_revisions',
        }
        assert asset_report['font_subset_available'] == assets.font_subset_capability()['available']
        assert asset_report['font_subset_hint'] and asset_report['hint']
        assert report['transactions'] == {
            'pending': ['p'], 'preparing': ['q'], 'restoring': True, 'save_conflicts': ['conflict'],
        }
        assert report['tasks']['unavailable'][0]['id'] == 't'
        assert report['issue_count'] == 5 and not report['healthy']
        assert report['jobs']['total'] == 1
        assert report['jobs']['with_missing_fields'] is None
        assert report['jobs']['jd_status'] == {'全文': 0, '部分': 1, '摘要': 0, 'UNKNOWN': 0}
        assert report['applications']['unlinked_count'] == 1
        assert report['link_suggestions']['items'][0]['candidates'][0]['job_id'] == 'a'
        assert before == snapshot(tmp_path)


    def test_fast_index_availability(self):
        for state in ('missing', 'corrupt', 'stale', 'ready'):
            with self.subTest(state=state):
                self.check_index_state(self.root / state, state)

    def check_index_state(self, tmp_path, state):
        tmp_path.mkdir()
        if state == 'corrupt':
            write(tmp_path, '索引/workspace.db', 'bad database')
        elif state in ('stale', 'ready'):
            index_db.rebuild(tmp_path)
            if state == 'stale':
                index_db.mark_stale(tmp_path)
        before = snapshot(tmp_path)
        report = run(tmp_path, 'doctor', '--fast')
        if state == 'ready':
            assert report['healthy'] and report['jobs']['total'] == 0
        else:
            assert not report['healthy'] and report['issue_count'] == 1
            assert report['jobs']['source'] == 'index_unavailable'
            assert report['jobs']['total'] is report['jobs']['jd_status'] is None
        assert before == snapshot(tmp_path)

    def test_fast_detects_unsynced_job_import(self):
        for batch in (None, '秋招'):
            with self.subTest(batch=batch):
                root = self.root / (batch or '平铺')
                write(root, 'jd.md', '岗位职责')
                index_db.rebuild(root)
                with mock.patch.object(index_db, 'upsert_job', side_effect=OSError('同步失败')):
                    imported = jobs.import_job(root, 'a', root / 'jd.md', {}, batch=batch)
                assert imported['index_sync_warning']
                before = snapshot(root)
                report = run(root, 'doctor', '--fast')
                assert not report['index']['stale']
                assert not report['healthy'] and report['issue_count'] == 1
                assert report['jobs']['source'] == 'index_mismatch'
                assert report['jobs']['total'] is report['jobs']['jd_status'] is report['jobs']['with_missing_fields'] is None
                assert 'index rebuild' in report['jobs']['hint']
                assert before == snapshot(root)
                index_db.rebuild(root)
                repaired = run(root, 'doctor', '--fast')
                assert repaired['healthy'] and repaired['jobs']['total'] == 1

    def test_fast_detects_replaced_job_with_same_count(self):
        write(self.root, '岗位/a/岗位.json', {'id': 'a'})
        index_db.rebuild(self.root)
        old_path = self.root / '岗位/a/岗位.json'
        stamp = old_path.stat()
        old_path.unlink()
        write(self.root, '岗位/b/岗位.json', {'id': 'b'})
        os.utime(self.root / '岗位/b/岗位.json', ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        report = run(self.root, 'doctor', '--fast')
        assert report['jobs']['source'] == 'index_mismatch'
        assert not report['healthy'] and report['issue_count'] == 1

    def test_fast_detects_unsynced_job_update(self):
        write(self.root, 'jd.md', '岗位职责')
        jobs.import_job(self.root, 'a', self.root / 'jd.md', {}, batch='秋招')
        index_db.rebuild(self.root)
        job = jobs.open_job(self.root, 'a')
        path = self.root / '岗位/批次/秋招/a/岗位.json'
        stamp = path.stat()
        with mock.patch.object(index_db, 'upsert_job', side_effect=OSError('同步失败')):
            updated = jobs.update(self.root, 'a', {'base': job, 'availability': 'active', 'actor': '测试'})
        assert updated['index_sync_warning']
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert path.stat().st_size != stamp.st_size
        report = run(self.root, 'doctor', '--fast')
        assert report['jobs']['source'] == 'index_mismatch'
        assert not report['healthy'] and report['issue_count'] == 1

    def test_fast_detects_changed_mtime_alone(self):
        write(self.root, '岗位/a/岗位.json', {'id': 'a'})
        index_db.rebuild(self.root)
        path = self.root / '岗位/a/岗位.json'
        stamp = path.stat()
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000))
        report = run(self.root, 'doctor', '--fast')
        assert report['jobs']['source'] == 'index_mismatch'
        assert not report['healthy'] and report['issue_count'] == 1
