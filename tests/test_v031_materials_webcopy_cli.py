"""Regression tests for v0.3.1 Pkg-3 using synthetic workspace fixtures."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from resume_workflow import (
    __version__, cli, doctor, jobs, materials, records, recovery, storage, supplements, tasks, webcopy, workspace,
)


REPO = Path(__file__).resolve().parents[1]
SOURCE = '# 合成主资料\n\n## 一、项目\n\n### 1.1 样例项目\n\n整理示例台账。\n'
COPY = (
    '# 合成直填库\n\n## 一、项目\n\n### 1.1 样例项目\n\n'
    '- **短版（20 字以内）**：整理示例台账。\n'
    '| 字段 | 内容 |\n| :--- | ---: |\n| 项目名称 | 样例项目 |\n'
    '\n### 1.2 样例项目二\n\n- **详版**：\n  核对样例清单。\n'
    '| 字段 | 内容 |\n| --- | --- |\n| 项目名称 | 样例项目二 |\n'
)


class MaterialsWebcopyCliTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.directory / 'data'
        self.root.mkdir()

    def write(self, relative, data):
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data.encode('utf-8') if isinstance(data, str) else data)
        return target

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes()
                for p in self.root.rglob('*') if p.is_file()}

    def run_cli(self, *args):
        return cli.execute(cli.parser().parse_args(['--data-root', str(self.root), *args]))

    def link_directory(self, target, outside):
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 1314:
                raise
            result = subprocess.run(['cmd', '/d', '/c', 'mklink', '/J', str(target),
                                     str(outside)], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_supplement_rechecks_changed_and_missing_dependencies_before_write(self):
        base = materials.initialize(self.root, '背景', SOURCE)
        updated = SOURCE + '\n核对合成清单。\n'
        first = self.write('fixtures/first.md', '示例依据一')
        second = self.write('fixtures/second.md', '示例依据二')
        refs = [{'kind': 'source', 'path': path.relative_to(self.root).as_posix()}
                for path in (first, second)]
        saved = supplements.add(self.root, 'example', {
            'material': '背景', 'base_revision': base['revision'], 'proposed_text': updated,
            'statement': '合成补充', 'confirmed_by': 'fixture', 'confirmation': '合成确认',
            'dependencies': refs,
        })
        first.write_text('修改后的示例依据', encoding='utf-8')
        second.unlink()
        before = self.snapshot()
        result = self.run_cli('supplement', 'apply', 'example')
        self.assertEqual(result['status'], 'conflict')
        self.assertEqual([change['ref'] for change in result['needs_review']], refs)
        self.assertEqual(result['needs_review'][0]['reason'], 'cited input changed')
        self.assertTrue(result['needs_review'][1]['reason'])
        self.assertEqual(supplements.show(self.root, 'example'), saved)
        self.assertEqual(self.snapshot(), before)

        first.write_text('示例依据一', encoding='utf-8')
        second.write_text('示例依据二', encoding='utf-8')
        applied = supplements.apply(self.root, 'example')
        self.assertEqual(applied['status'], 'saved')
        self.assertEqual(supplements.apply(self.root, 'example'), applied)

    def test_record_scans_reject_hardlinked_files_before_reading(self):
        outside = self.directory / 'outside.json'
        outside.write_bytes(b'{"kind":"application","id":"outside","data":{}}')
        linked = self.root / '业务记录/example/当前.json'
        linked.parent.mkdir(parents=True)
        os.link(outside, linked)
        for scan in (records.list_records, records.applications_by_task,
                     lambda root: records.job_records_bundle(root, 'example')):
            with self.subTest(scan=scan), self.assertRaisesRegex(ValueError, 'hard-linked'):
                scan(self.root)

    def test_record_scan_rejects_linked_directory_before_looking_for_record(self):
        outside = self.directory / 'outside'
        outside.mkdir()
        self.link_directory(self.root / '业务记录/linked', outside)
        with self.assertRaisesRegex(ValueError, 'linked path forbidden'):
            records.list_records(self.root)

    def test_doctor_reports_unsafe_discovered_files_and_keeps_scanning(self):
        outside = self.directory / 'outside.json'
        outside.write_bytes(b'{"kind":"application","id":"outside","data":{}}')
        linked_paths = ('业务记录/example/当前.json', '筛选/example/记录.json',
                        '任务/example/任务.json', '岗位/批次/example/item/岗位.json',
                        '交付/example/r1/资源/file.bin', '资产池/file.bin',
                        '历史/保存冲突/example/result.json')
        for rel in linked_paths:
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            os.link(outside, target)
        self.write('岗位/valid/岗位.json', storage.json_bytes({'id': 'valid', 'jd_status': '摘要'}))
        before = self.snapshot()
        result = doctor.diagnose(self.root)
        self.assertFalse(result['healthy'])
        self.assertEqual(result['jobs']['total'], 1)
        self.assertEqual(result['applications']['total'], 0)
        self.assertEqual({item['path'] for item in result['invalid_paths']}, set(linked_paths))
        self.assertTrue(all('hard-linked' in item['error'] for item in result['invalid_paths']))
        self.assertEqual(self.snapshot(), before)

    def test_doctor_rejects_linked_directory_before_descent(self):
        outside = self.directory / 'outside'
        outside.mkdir()
        (outside / '岗位.json').write_text('{', encoding='utf-8')
        self.link_directory(self.root / '岗位/linked', outside)
        result = doctor.diagnose(self.root)
        self.assertEqual(result['jobs']['total'], 0)
        self.assertEqual([item['path'] for item in result['invalid_paths']], ['岗位/linked'])

    def test_fast_doctor_skips_links_in_flat_and_batch_jobs(self):
        outside = self.directory / 'outside'
        outside.mkdir()
        (outside / '岗位.json').write_text('{}', encoding='utf-8')
        links = ('岗位/linked', '岗位/批次/linked', '岗位/批次/b/linked')
        for relative in links:
            self.link_directory(self.root / relative, outside)
        manifest = self.root / '岗位/a/岗位.json'
        manifest.parent.mkdir()
        os.link(outside / '岗位.json', manifest)
        report = self.run_cli('workspace', 'doctor', '--fast')
        self.assertEqual({item['path'] for item in report['invalid_paths']}, {*links, '岗位/a/岗位.json'})
        self.assertFalse(report['healthy'])

    def test_doctor_reports_invalid_restore_marker_and_webcopy_history(self):
        materials.initialize(self.root, '背景', SOURCE)
        self.write(webcopy.DEFAULT_WEBCOPY_REL, COPY)
        head = self.root / '历史/主资料/背景/current.json'
        outside = self.directory / 'outside.json'
        head.replace(outside)
        os.link(outside, head)
        os.link(outside, self.root / '.restoring')
        before = self.snapshot()
        result = self.run_cli('workspace', 'doctor')
        self.assertEqual({item['path'] for item in result['invalid_paths']},
                         {'.restoring', '历史/主资料/背景/current.json'})
        self.assertFalse(result['healthy'])
        self.assertEqual(self.snapshot(), before)

    def test_doctor_leaves_damaged_index_untouched_for_bucketed_task(self):
        jd = self.write('fixtures/jd.md', '# 合成岗位\n\n核对示例清单。')
        job = jobs.import_job(self.root, 'example-job', jd, {'jd_status': '全文'}, batch='fixture')
        tasks.create_task(self.root, 'example-task', 'example-job', 'fixture')
        tasks.save_revision(self.root, 'example-task', {'content': {}, 'config': {}}, 'fixture')
        self.write(job['jd'], '# 合成岗位\n\n复核更新后的示例清单。')
        self.write('索引/workspace.db', b'synthetic damaged index')
        before = self.snapshot()
        result = self.run_cli('workspace', 'doctor')
        self.assertTrue(result['index']['stale'])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(result['tasks']['unavailable'], [])
        self.assertEqual(result['tasks']['needs_review'], [{'id': 'example-task', 'needs_review': ['JD']}])

    def test_doctor_link_suggestions_use_historical_job_aliases(self):
        jobs.import_job(self.root, 'example-job', None, {'recruitment_entity': '示例机构', '岗位名称': '示例岗位'})
        self.write('业务记录/example-app/当前.json', storage.json_bytes({
            'id': 'example-app', 'kind': 'application', 'actor': 'fixture', 'revision': 'r1',
            'recorded_at': '2026-01-01', 'evidence': [],
            'data': {'state': 'draft', 'company': '示例机构', 'job_title': '示例岗位'},
        }))
        before = self.snapshot()
        report = self.run_cli('workspace', 'doctor', '--suggest-links')
        suggestion, = report['link_suggestions']['items']
        candidate, = suggestion['candidates']
        self.assertEqual((candidate['job_id'], candidate['company'], candidate['title']),
                         ('example-job', '示例机构', '示例岗位'))
        self.assertEqual(self.snapshot(), before)

    def test_workspace_init_recreates_directories_and_preserves_same_binding(self):
        config = self.directory / 'workspace.json'
        args = ('--workspace', str(config), 'workspace', 'init')
        created = self.run_cli(*args)
        self.assertEqual(created['data_root'], str(self.root))
        for relative in ('配置', '主资料', '网申资料'):
            self.assertTrue((self.root / relative).is_dir())
        (self.root / '网申资料').rmdir()
        self.assertEqual(self.run_cli(*args), created)
        self.assertTrue((self.root / '网申资料').is_dir())
        with self.assertRaises(FileExistsError):
            workspace.configure(config, self.directory / 'other')

    def test_workspace_open_reports_optional_files_read_only(self):
        keys = {'profile_config': '配置/profile.json',
                'personal_guide': '主资料/个人制稿习惯.md'}
        empty = self.run_cli('workspace', 'open')
        self.assertEqual(self.snapshot(), {})
        for key, relative in keys.items():
            self.assertEqual(empty[key], {'path': str(self.root / relative), 'exists': False})
            self.write(relative, 'fixture')
        before = self.snapshot()
        populated = self.run_cli('workspace', 'open')
        for key, relative in keys.items():
            self.assertEqual(populated[key], {'path': str(self.root / relative), 'exists': True})
        self.assertEqual(self.snapshot(), before)

    def test_search_and_reindex_default_to_existing_official_materials(self):
        self.write('主资料/背景.md', SOURCE)
        self.write('主资料/偏好.md', '示例检索偏好。')
        self.write('主资料/个人制稿习惯.md', '示例检索指南。')
        before = self.snapshot()
        hits = materials.search(self.root, '示例')
        self.assertEqual({row['name'] for row in hits}, {'背景', '偏好'})
        self.assertTrue(all(row['dirty'] and row['revision'] is None for row in hits))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(materials.reindex(self.root), [
            materials.peek_material(self.root, name)['revision'] for name in ('背景', '偏好')
        ])
        with self.assertRaises(ValueError):
            materials.search(self.root, '示例', ['个人制稿习惯'])
        with self.assertRaises(FileNotFoundError):
            materials.reindex(self.root, ['兴趣'])

    def test_missing_default_webcopy_cli_guides_setup_and_example_is_usable(self):
        before = self.snapshot()
        result = self.run_cli('webcopy', 'status')
        self.assertFalse(result['exists'])
        self.assertIn('examples/webcopy.example.md', result['next_step'])
        self.assertEqual(self.snapshot(), before)
        with self.assertRaises(FileNotFoundError):
            webcopy.status(self.root)
        with self.assertRaises(FileNotFoundError):
            self.run_cli('webcopy', 'status', '--file', 'missing.md')
        example = (REPO / 'examples/webcopy.example.md').read_text(encoding='utf-8')
        parsed = webcopy.parse_webcopy(example)
        self.assertTrue(any(entry['fields'] for entry in parsed['entries']))
        self.assertTrue(any('短版' in item['label'] for item in parsed['snippets']))
        self.assertTrue(any('详版' in item['label'] for item in parsed['snippets']))
        self.assertFalse(parsed['format_issues'])

    def test_status_reports_pending_preparing_and_restoring_read_only(self):
        self.assertEqual(self.run_cli('status')['status'], 'ready')
        pending = self.root / '.pending' / 'example-pending'
        preparing = self.root / '.preparing' / 'example-preparing'
        pending.mkdir(parents=True)
        status = self.run_cli('status')
        self.assertEqual(status['status'], 'needs_resume')
        self.assertEqual(status['pending_transactions'], ['.pending/example-pending'])
        self.assertIn('`resume`', status['next_step'])
        pending.rmdir()
        preparing.mkdir(parents=True)
        status = self.run_cli('status')
        self.assertEqual(status['status'], 'needs_resume')
        self.assertEqual(status['pending_transactions'], ['.preparing/example-preparing'])
        pending.mkdir()
        self.assertEqual(self.run_cli('status')['pending_transactions'],
                         ['.pending/example-pending', '.preparing/example-preparing'])
        self.write('.restoring', storage.json_bytes({'state': 'restoring'}))
        before = self.snapshot()
        status = self.run_cli('status')
        self.assertEqual(status['status'], 'needs_resume')
        self.assertEqual(status['pending_transactions'],
                         ['.pending/example-pending', '.preparing/example-preparing', '.restoring'])
        self.assertIn('restore', status['next_step'])
        self.assertEqual(self.snapshot(), before)
        with self.assertRaisesRegex(ValueError, 'unfinished checkpoint restore'):
            self.run_cli('material', 'reindex')

    def test_current_profile_controls_coverage_staleness_and_incremental_targets(self):
        original = materials.initialize(self.root, '背景', SOURCE)
        self.write(webcopy.DEFAULT_WEBCOPY_REL, COPY)
        profile_path = '配置/profile.json'
        self.write(profile_path, '{"webcopy":{"entry_mappings":{"1.1":["1.2"],"example":["1.2"]}}}')
        webcopy.sync_baseline(self.root)
        materials.write_material(self.root, '背景', original['revision'], SOURCE + '\n完成核对。\n')
        self.write(profile_path, '{"webcopy":{"entry_mappings":{"1.1":["1.1"],"example":["1.1"]}}}')
        self.write(webcopy.DEFAULT_WEBCOPY_REL, COPY.replace('整理示例台账。', '复核示例台账。'))
        status = webcopy.status(self.root)
        self.assertEqual(status['sync']['stale_entries'][0]['affected_webcopy_ids'], ['1.1'])
        self.assertEqual([item['id'] for item in status['coverage']['webcopy_only_entries']], ['1.2'])
        self.assertEqual([item['id'] for item in webcopy.show_snippets(self.root, entry_id='example')['items']],
                         ['1.1'])
        synced = webcopy.sync_baseline(self.root, entries=['1.1'])
        self.assertEqual(synced['status_after']['webcopy_locally_edited'], [])
        self.write(profile_path, '{"webcopy":{"entry_mappings":{}}}')
        self.assertEqual(webcopy.status(self.root)['coverage']['missing_in_webcopy'], [])
        self.assertEqual(storage.read_json(self.root / webcopy.SYNC_STATE_REL)['entry_mappings'],
                         {'1.1': ['1.1'], 'example': ['1.1']})

    def test_sync_state_isolated_by_normalized_library_path_and_source(self):
        materials.initialize(self.root, '背景', SOURCE)
        materials.initialize(self.root, '兴趣', SOURCE.replace('台账', '沙盘'))
        default = self.write(webcopy.DEFAULT_WEBCOPY_REL, COPY)
        other = self.write('网申资料/other.md', COPY)
        states = []
        for file, source in ((None, '背景'), (other, '背景'), (default, '兴趣'), (other, '兴趣')):
            with self.subTest(file=file, source=source):
                self.assertFalse(webcopy.status(self.root, webcopy_file=file,
                                                source_material=source)['sync']['initialized'])
                synced = webcopy.sync_baseline(self.root, webcopy_file=file, source_material=source)
                states.append(synced['state_path'])
                self.assertEqual(synced['status_after']['stale_count'], 0)
        self.assertEqual(len(set(states)), 4)
        self.assertEqual(states[0], webcopy.SYNC_STATE_REL)
        for file, source, state in ((default, '背景', states[0]), ('网申资料/./other.md', '背景', states[1]),
                                    (None, '兴趣', states[2]), ('网申资料\\other.md', '兴趣', states[3])):
            inspected = webcopy.status(self.root, webcopy_file=file, source_material=source)['sync']
            self.assertEqual(inspected['state_path'], state)
            self.assertEqual(inspected['stale_count'], 0)

    def test_default_legacy_baseline_keeps_hashes_and_ignores_historical_mappings(self):
        original = materials.initialize(self.root, '背景', SOURCE)
        default = self.write(webcopy.DEFAULT_WEBCOPY_REL, COPY)
        entries = materials.parse_entries(SOURCE)
        old = {
            'format': 'resume-workflow-webcopy-sync/1', 'source_material': '背景',
            'source_revision': original['revision'], 'webcopy_path': webcopy.DEFAULT_WEBCOPY_REL,
            'entry_mappings': {'1.1': ['1.2']}, 'synced_at': '2026-01-01T00:00:00+00:00',
            'source_entries': {'1.1': {'title': entries[0]['title'], 'sha256': entries[0]['sha256']}},
            'webcopy_entries': {},
        }
        self.write(webcopy.SYNC_STATE_REL, storage.json_bytes(old))
        self.write('主资料/背景.md', SOURCE + '\n示例更新。\n')
        before = self.snapshot()
        status = webcopy.status(self.root, webcopy_file=default)['sync']
        self.assertTrue(status['initialized'])
        self.assertEqual(status['synced_source_revision'], original['revision'])
        self.assertEqual(status['stale_entries'][0]['affected_webcopy_ids'], ['1.1'])
        self.assertEqual(self.snapshot(), before)

    def test_legacy_absolute_baseline_only_matches_its_recorded_workspace(self):
        materials.initialize(self.root, '背景', SOURCE)
        default = self.write(webcopy.DEFAULT_WEBCOPY_REL, COPY)
        webcopy.sync_baseline(self.root)
        path = self.root / webcopy.SYNC_STATE_REL
        old = storage.read_json(path)
        old['webcopy_path'] = str(default)
        for key in ('source_dirty', 'source_base_revision'):
            old.pop(key, None)
        self.write(webcopy.SYNC_STATE_REL, storage.json_bytes(old))
        self.assertTrue(webcopy.status(self.root)['sync']['initialized'])
        checkpoint = self.directory / 'checkpoint'
        restored = self.directory / 'restored'
        recovery.checkpoint(self.root, checkpoint)
        recovery.restore_checkpoint(checkpoint, restored)
        sync = webcopy.status(restored)['sync']
        self.assertFalse(sync['initialized'])
        self.assertIsNone(sync['state_path'])

    def test_legacy_custom_library_baseline_is_read_and_migrated_on_sync(self):
        materials.initialize(self.root, '背景', SOURCE + '\n### 1.2 样例项目二\n\n核对样例清单。\n')
        self.write(webcopy.DEFAULT_WEBCOPY_REL, COPY)
        custom = self.write('网申资料/custom.md', COPY)
        for recorded in ('网申资料/./custom.md', str(custom)):
            with self.subTest(recorded=recorded):
                state_rel = webcopy.sync_baseline(self.root, webcopy_file=custom)['state_path']
                state_path = self.root / state_rel
                old = storage.read_json(state_path)
                state_path.unlink()
                self.write(webcopy.SYNC_STATE_REL, storage.json_bytes({**old, 'webcopy_path': recorded}))
                before = self.snapshot()
                status = webcopy.status(self.root, webcopy_file=custom)['sync']
                self.assertTrue(status['initialized'])
                self.assertEqual(status['state_path'], webcopy.SYNC_STATE_REL)
                self.assertEqual(status['stale_count'], 0)
                self.assertFalse(webcopy.status(self.root)['sync']['initialized'])
                self.assertEqual(self.snapshot(), before)

                synced = webcopy.sync_baseline(self.root, webcopy_file=custom, entries=['1.1'])
                self.assertEqual(synced['state_path'], state_rel)
                self.assertEqual(synced['status_after']['state_path'], state_rel)
                self.assertEqual(synced['status_after']['stale_count'], 0)
                self.assertEqual(storage.read_json(state_path)['source_entries']['1.2'], old['source_entries']['1.2'])

    def test_dirty_checklist_and_webcopy_distinguish_current_and_base_revision(self):
        initial = materials.initialize(self.root, '背景', SOURCE)
        self.write(webcopy.DEFAULT_WEBCOPY_REL, COPY)
        webcopy.sync_baseline(self.root)
        self.write('主资料/背景.md', SOURCE + '\n待接收示例。\n')
        before = self.snapshot()
        checklist = materials.export_application_checklist(self.root)
        self.assertIsNone(checklist['revision'])
        self.assertTrue(checklist['dirty'])
        self.assertEqual(checklist['base_revision'], initial['revision'])
        self.assertIn('uncommitted', checklist['markdown'])
        self.assertIn('待接收示例', checklist['markdown'])
        status = self.run_cli('webcopy', 'status')
        self.assertIsNone(status['source_revision'])
        self.assertTrue(status['source_dirty'])
        self.assertEqual(status['source_base_revision'], initial['revision'])
        self.assertEqual(status['sync']['stale_count'], 1)
        self.assertEqual(self.snapshot(), before)

        synced = self.run_cli('webcopy', 'sync')
        self.assertIsNone(synced['source_revision'])
        self.assertTrue(synced['source_dirty'])
        self.assertEqual(synced['source_base_revision'], initial['revision'])
        self.assertTrue(synced['status_after']['synced_source_dirty'])
        self.assertEqual(synced['status_after']['synced_source_base_revision'], initial['revision'])
        accepted = materials.read_material(self.root, '背景')['revision']
        status = webcopy.status(self.root)
        self.assertFalse(status['source_dirty'])
        self.assertEqual(status['source_revision'], accepted)
        self.assertIsNone(status['sync']['synced_source_revision'])
        self.assertTrue(status['sync']['synced_source_dirty'])

    def test_unaccepted_source_without_history_has_no_base_revision(self):
        self.write('主资料/背景.md', SOURCE)
        self.write(webcopy.DEFAULT_WEBCOPY_REL, COPY)
        checklist = materials.export_application_checklist(self.root)
        self.assertTrue(checklist['dirty'])
        self.assertIsNone(checklist['base_revision'])
        synced = webcopy.sync_baseline(self.root)
        self.assertTrue(synced['source_dirty'])
        self.assertIsNone(synced['source_base_revision'])

    def test_field_table_terminates_inline_short_and_multiline_long_snippets(self):
        entries = webcopy.parse_webcopy(COPY)['entries']
        for entry, sentence in zip(entries, ('整理示例台账。', '核对样例清单。')):
            with self.subTest(entry=entry['id']):
                snippet, = entry['snippets']
                self.assertEqual(snippet['text'], sentence)
                self.assertEqual(snippet['char_count'], len(sentence))
                self.assertEqual(entry['fields'], [
                    {'field': '项目名称', 'value': entry['title'], 'extra': []}
                ])

    @unittest.skipUnless(shutil.which('pwsh') or shutil.which('powershell'), 'PowerShell required')
    def test_wrapper_uses_repository_package_when_cwd_has_same_package_name(self):
        ps = shutil.which('pwsh') or shutil.which('powershell')
        fake_package = self.root / 'resume_workflow'
        fake_package.mkdir()
        (fake_package / '__init__.py').write_text("__version__ = '0.0.0-shadow'\n", encoding='utf-8')
        (fake_package / '__main__.py').write_text(
            'import json\n'
            'from pathlib import Path\n'
            'from . import __version__\n'
            "print(json.dumps({'version': __version__, 'package_path': str(Path(__file__).parent)}))\n",
            encoding='utf-8',
        )
        env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
        env.pop('PYTHONSAFEPATH', None)
        result = subprocess.run(
            [ps, '-NoProfile', '-File', str(REPO / 'workflow.ps1'), 'version'],
            cwd=self.root, env=env, capture_output=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        version = json.loads(result.stdout)
        self.assertEqual(version['version'], __version__)
        self.assertEqual(Path(version['package_path']), REPO / 'resume_workflow')

    @unittest.skipUnless(shutil.which('pwsh') or shutil.which('powershell'), 'PowerShell required')
    def test_wrapper_preserves_relative_workspace_and_prefers_local_venv(self):
        ps = shutil.which('pwsh') or shutil.which('powershell')
        script_dir = self.directory / 'script'
        script_dir.mkdir()
        script = script_dir / 'workflow.ps1'
        shutil.copyfile(REPO / script.name, script)
        shutil.copytree(REPO / 'resume_workflow', script_dir / 'resume_workflow',
                        ignore=shutil.ignore_patterns('__pycache__'))
        config = self.root / 'workspace.json'
        config.write_text(json.dumps({'data_root': '.'}), encoding='utf-8')
        python_path = shutil.which('python')
        self.assertIsNotNone(python_path)
        env = {**os.environ, 'PYTHONPATH': str(self.directory / 'existing-pythonpath'),
               'PYTHONIOENCODING': 'utf-8'}
        command = [ps, '-NoProfile', '-File', str(script), '--workspace', './workspace.json',
                   'workspace', 'open']
        fallback = subprocess.run(command, cwd=self.root, env=env, capture_output=True, timeout=20)
        self.assertEqual(fallback.returncode, 0, fallback.stderr.decode('utf-8', errors='replace'))
        self.assertTrue(Path(json.loads(fallback.stdout)['data_root']).samefile(self.root))
        if os.name == 'nt':
            # A valid executable with a distinguishable failure proves the local path wins over PATH.
            local = script_dir / '.venv' / 'Scripts' / 'python.exe'
            local.parent.mkdir(parents=True)
            shutil.copyfile(shutil.which('where.exe'), local)
            selected = subprocess.run(command, cwd=self.root, env=env, capture_output=True, timeout=20)
            self.assertNotEqual(selected.returncode, 0)
            self.assertFalse(selected.stdout.lstrip().startswith(b'{'))


class DocumentationTest(unittest.TestCase):
    def test_pkg3_operator_guides_match_current_cli(self):
        readme = (REPO / 'README.md').read_text(encoding='utf-8')
        self.assertIn('Node.js 22+', readme)
        self.assertIn('examples/webcopy.example.md', readme)
        self.assertIn('网申资料/背景素材库_网申直填专用版.md', readme)
        self.assertIn('UNKNOWN', (REPO / 'AGENTS.md').read_text(encoding='utf-8'))
        reference = (REPO / 'docs/cli-reference.md').read_text(encoding='utf-8')
        self.assertIn('needs_resume', reference)
        self.assertIn('exists: false', reference)
        guide = (REPO / 'docs/网申可选接入.md').read_text(encoding='utf-8')
        self.assertIn('webcopy export-payload', guide)
        self.assertIn('外部跟踪工具', guide)
