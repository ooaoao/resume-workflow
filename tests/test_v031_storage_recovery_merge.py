import hashlib
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from resume_workflow import index_db, jobs, legacy, merge, migration, records, recovery
from resume_workflow import storage as s, tasks, workspace_layout


class StorageRecoveryMergeTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / 'target'
        self.source = self.base / 'source'

    def migration_spec(self):
        old = self.source / '05_岗位任务/old'
        s.atomic(old / 'JD_原始.md', b'JD one')
        s.atomic(old / 'content.json', s.json_bytes({'sections': []}))
        s.atomic(old / 'config.json', s.json_bytes({}))
        return {'source_root': str(self.source), 'tasks': [{
            'id': 'task', 'path': '05_岗位任务/old', 'content': 'content.json',
            'config': 'config.json', 'job_id': 'job', 'jd_status': '全文',
        }]}

    def merge_spec(self, source=None):
        return {'source_root': str(source or self.source), 'source_kind': 'synthetic',
                'target_kind': 'synthetic'}

    def add_job(self, root, identity='job', jd=b'JD one'):
        source = self.base / 'jd.md'
        s.atomic(source, jd)
        return jobs.import_job(root, identity, source, {'jd_status': '全文'})

    def test_a02_rejects_unrelated_existing_job_even_with_identical_jd(self):
        unrelated = self.add_job(self.root)
        with self.assertRaises(ValueError):
            migration.import_workspace(self.root, 'intake', self.migration_spec())
        self.assertEqual(jobs.open_job(self.root, 'job')['original'], unrelated['original'])
        self.assertFalse(s.exists(self.root / '任务/task/任务.json'))

    def test_a02_rejects_unowned_empty_task_even_with_expected_job_and_legacy_id(self):
        spec = self.migration_spec()
        with patch.object(tasks, 'save_revision', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                migration.import_workspace(self.root, 'intake', spec)
        task_file = self.root / '任务/task/任务.json'
        task_file.unlink()
        tasks.create_task(self.root, 'task', 'job', 'author', legacy_id='old')
        before = task_file.read_bytes()
        with self.assertRaises(ValueError):
            migration.import_workspace(self.root, 'intake', spec)
        self.assertEqual(task_file.read_bytes(), before)

    def test_a02_rejects_changed_binding_or_jd_when_resuming_a_task(self):
        spec = self.migration_spec()
        with patch.object(tasks, 'save_revision', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                migration.import_workspace(self.root, 'intake', spec)
        task_file = self.root / '任务/task/任务.json'
        task = s.read_json(task_file)
        s.atomic(task_file, s.json_bytes({**task, 'job_id': 'other'}))
        self.add_job(self.root, 'other')
        with self.assertRaises(ValueError):
            migration.import_workspace(self.root, 'intake', spec)
        self.assertEqual(s.read_json(task_file)['job_id'], 'other')
        s.atomic(task_file, s.json_bytes(task))
        jd = self.root / jobs.open_job(self.root, 'job')['jd']
        s.atomic(jd, b'JD two')
        with self.assertRaises(ValueError):
            migration.import_workspace(self.root, 'intake', spec)
        self.assertIsNone(tasks.load(self.root, 'task')['current_revision'])

    def test_a02_reuses_verified_empty_and_completed_steps_on_retry(self):
        spec = self.migration_spec()
        with patch.object(tasks, 'save_revision', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                migration.import_workspace(self.root, 'intake', spec)
        task_file = self.root / '任务/task/任务.json'
        revision_writer = tasks.save_revision

        def stop_after_save(*args, **kwargs):
            revision_writer(*args, **kwargs)
            raise OSError('after save')

        with patch.object(tasks, 'save_revision', side_effect=stop_after_save):
            with self.assertRaisesRegex(OSError, 'after save'):
                migration.import_workspace(self.root, 'intake', spec)
        before = task_file.read_bytes()
        revision = tasks.load(self.root, 'task')['current_revision']
        result = migration.import_workspace(self.root, 'intake', spec)
        self.assertEqual(result['tasks']['task']['revision'], revision)
        self.assertEqual(task_file.read_bytes(), before)
        self.assertEqual(migration.import_workspace(self.root, 'intake', spec)['tasks'], result['tasks'])
        s.atomic(self.root / jobs.open_job(self.root, 'job')['jd'], b'JD two')
        with self.assertRaises(ValueError):
            migration.import_workspace(self.root, 'intake', spec)

    def test_a02_rejects_same_jd_bytes_at_a_different_job_binding(self):
        spec = self.migration_spec()
        with patch.object(tasks, 'save_revision', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                migration.import_workspace(self.root, 'intake', spec)
        other = self.add_job(self.root, 'other')
        job_file = self.root / '岗位/job/岗位.json'
        job = s.read_json(job_file)
        s.atomic(job_file, s.json_bytes({**job, 'jd': other['jd']}))
        with self.assertRaises(ValueError):
            migration.import_workspace(self.root, 'intake', spec)
        self.assertIsNone(tasks.load(self.root, 'task')['current_revision'])

    def test_r2_migration_rechecks_jd_after_an_intervening_job_update(self):
        spec = self.migration_spec()
        save_revision = tasks.save_revision

        def save_after_update(*args, **kwargs):
            jobs.update(self.root, 'job', {
                'base': jobs.open_job(self.root, 'job'), 'actor': 'fixture-editor',
                'base_jd': 'JD one', 'jd_text': 'JD two',
            })
            return save_revision(*args, **kwargs)

        with patch.object(tasks, 'save_revision', side_effect=save_after_update):
            with self.assertRaisesRegex(s.Conflict, 'JD'):
                migration.import_workspace(self.root, 'intake', spec)
        self.assertIsNone(tasks.load(self.root, 'task')['current_revision'])
        self.assertEqual(tasks.versions(self.root, 'task'), [])

    def test_r2_migration_returns_committed_conversion_when_index_sync_fails(self):
        spec = self.migration_spec()
        for entry in ('upsert_legacy_sources_batch', 'upsert_job', 'upsert_task'):
            with self.subTest(entry=entry):
                root = self.base / entry
                index_db.rebuild(root)
                with patch.object(index_db, entry, side_effect=ValueError('invalid index input')):
                    result = migration.import_workspace(root, 'intake', spec)
                self.assertIn('invalid index input', result['index_sync_warning'])
                self.assertEqual((root / '索引/.index-stale').read_bytes(), b'stale\n')
                revision = tasks.load(root, 'task')['current_revision']
                self.assertEqual(result['tasks']['task']['revision'], revision)
                folder, _ = tasks.get_revision(root, 'task', revision)
                self.assertEqual((folder / '依据/JD.md').read_bytes(), b'JD one')

    def test_a03_locks_both_workspaces_in_same_order_through_merge(self):
        self.add_job(self.source, 'source-job')
        self.add_job(self.root, 'target-job')
        report = '网申材料/report.txt'
        s.atomic(self.source / report, b'synthetic receipt')
        s.atomic(self.source / '业务记录/application/历史/revision.json', s.json_bytes({
            'kind': 'application', 'data': {'report_path': report},
        }))
        real_lock = s.lock
        enumerate_files = workspace_layout.iter_domain_files
        report_paths = records.application_report_paths
        commit = s.commit

        for identity, source, target in (('forward', self.source, self.root),
                                         ('reverse', self.root, self.source)):
            with self.subTest(source=source.name):
                acquired = []
                checked = []

                @contextmanager
                def observe_lock(root, *args, **kwargs):
                    with real_lock(root, *args, **kwargs):
                        acquired.append(Path(root))
                        yield

                def verify_locks(stage):
                    checked.append(stage)
                    for root in (source, target):
                        with self.assertRaises(s.WorkspaceBusyError), real_lock(root, timeout=0):
                            self.fail('workspace write was possible during merge')

                def enumerate_with_check(*args, **kwargs):
                    verify_locks('enumeration')
                    return enumerate_files(*args, **kwargs)

                def reports_with_check(row):
                    verify_locks('dependency preflight')
                    return report_paths(row)

                def commit_with_check(root, changes, *args):
                    if any(relative.endswith('/岗位.json') for relative in changes):
                        verify_locks('copy')
                    return commit(root, changes, *args)

                with (patch.object(s, 'lock', side_effect=observe_lock),
                      patch.object(workspace_layout, 'iter_domain_files', side_effect=enumerate_with_check),
                      patch.object(records, 'application_report_paths', side_effect=reports_with_check),
                      patch.object(s, 'commit', side_effect=commit_with_check)):
                    merge.import_saved(target, identity, self.merge_spec(source))
                self.assertEqual(acquired, sorted((self.source, self.root)))
                self.assertEqual(checked, ['enumeration', 'dependency preflight', 'copy'])

        with patch.object(s, 'lock', side_effect=AssertionError('same root must not be double locked')):
            with self.assertRaises(ValueError):
                merge.import_saved(self.root, 'same', self.merge_spec(self.root / '..' / self.root.name))

    def test_a04_detects_an_edit_made_while_syncing_staged_replacement(self):
        target = self.root / 'document.txt'
        s.atomic(target, b'original')
        fsync = s.os.fsync

        def edit_during_fsync(fd):
            fsync(fd)
            if list(self.root.glob('.tmp.*.part')):
                target.write_bytes(b'external edit')

        with s.lock(self.root):
            tx = s.prepare(self.root, {'document.txt': b'replacement'})
            with patch.object(s.os, 'fsync', side_effect=edit_during_fsync):
                with self.assertRaises(s.Conflict):
                    s.finish(self.root, tx)
        self.assertEqual(target.read_bytes(), b'external edit')
        self.assertEqual(list(self.root.glob('.tmp.*.part')), [])
        self.assertEqual(list((self.root / '.pending').iterdir()), [])
        archive, = (self.root / '历史/保存冲突').iterdir()
        self.assertEqual((archive / '0.after').read_bytes(), b'replacement')
        self.assertEqual((archive / '0.current').read_bytes(), b'external edit')

    def add_historical_report(self, root):
        record = '业务记录/application/历史/revision.json'
        report = '05_岗位任务/receipt.txt'
        s.atomic(root / record, s.json_bytes({
            'kind': 'application', 'data': {'receipt_path': report},
        }))
        s.atomic(root / report, b'synthetic receipt')
        return record, report

    def test_a05_checkpoint_captures_history_and_rejects_missing_report(self):
        _, report = self.add_historical_report(self.root)
        snapshot = self.base / 'checkpoint'
        result = recovery.checkpoint(self.root, snapshot)
        self.assertIn(report, result['captured_sources'])
        self.assertEqual((snapshot / 'data' / report).read_bytes(), b'synthetic receipt')
        (self.root / report).unlink()
        with self.assertRaisesRegex(FileNotFoundError, 'receipt.txt'):
            recovery.checkpoint(self.root, self.base / 'missing')

    def test_a05_legacy_checkpoint_and_merge_require_reports_from_history(self):
        record, report = self.add_historical_report(self.source)
        snapshot = self.base / 'checkpoint'
        data = (self.source / record).read_bytes()
        s.atomic(snapshot / 'data' / record, data)
        s.atomic(snapshot / '.checkpoint.json', s.json_bytes({
            'format': 'resume-workflow-checkpoint/1', 'complete': True,
            'files': 1, 'bytes': len(data), 'baseline_roots': ['05_岗位任务'],
            'coverage': 'synthetic',
        }))
        (self.root / report).parent.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'receipt.txt'):
            recovery.restore(snapshot, self.root)
        with self.assertRaisesRegex(ValueError, 'receipt.txt'):
            merge.import_saved(self.root, 'merge', self.merge_spec())
        self.assertFalse((self.root / record).exists())
        s.atomic(self.root / report, b'synthetic receipt')
        self.assertEqual(merge.import_saved(self.root, 'merge', self.merge_spec())['copied'], 1)
        self.assertEqual(recovery.restore(snapshot, self.root)['restored_files'], 0)

    def test_a10_manifests_reject_missing_resized_or_equal_length_edits(self):
        s.atomic(self.source / 'record.txt', b'alpha')
        s.atomic(self.source / 'other.txt', b'beta')
        for create, marker, prefix in (
            (recovery.backup, '.snapshot.json', ''),
            (recovery.checkpoint, '.checkpoint.json', 'data'),
        ):
            for label, replacement in (('missing', None), ('resized', b'longer'), ('edited', b'omega')):
                with self.subTest(create=create.__name__, damage=label):
                    snapshot = self.base / f'{create.__name__}-{label}'
                    create(self.source, snapshot)
                    descriptor = s.read_json(snapshot / marker)
                    self.assertIn({'path': 'record.txt', 'size': 5,
                                   'sha256': hashlib.sha256(b'alpha').hexdigest()}, descriptor['manifest'])
                    item = snapshot / prefix / 'record.txt'
                    if replacement is None:
                        item.unlink()
                    else:
                        item.write_bytes(replacement)
                    with self.assertRaisesRegex(ValueError, 'record.txt'):
                        recovery.restore(snapshot, self.root)
                    self.assertFalse(self.root.exists())
                    s.atomic(item, b'alpha')
                    destination = self.base / f'{snapshot.name}-restored'
                    result = recovery.restore(snapshot, destination)
                    self.assertEqual(result['verification_scope'], 'manifest-sha256')
                    self.assertEqual((destination / 'other.txt').read_bytes(), b'beta')

    def test_a10_labels_legacy_snapshot_verification(self):
        snapshot = self.base / 'legacy-backup'
        s.atomic(snapshot / '.snapshot.json', s.json_bytes({
            'format': 'resume-workflow-snapshot/1', 'complete': True,
        }))
        s.atomic(snapshot / 'record.txt', b'alpha')
        self.assertEqual(recovery.restore(snapshot, self.root)['verification_scope'], 'completion-marker')
        checkpoint = self.base / 'legacy-checkpoint'
        s.atomic(checkpoint / '.checkpoint.json', s.json_bytes({
            'format': 'resume-workflow-checkpoint/1', 'complete': True,
            'files': 1, 'bytes': 5, 'baseline_roots': [], 'coverage': 'synthetic',
        }))
        s.atomic(checkpoint / 'data/record.txt', b'alpha')
        self.assertEqual(recovery.restore(checkpoint, self.root)['verification_scope'], 'file-count-and-size')

    def test_a26_first_job_list_includes_jobs_from_successful_merge(self):
        self.add_job(self.root, 'original')
        self.add_job(self.source, 'incoming')
        index_db.rebuild(self.root)
        self.assertEqual([row['id'] for row in jobs.list_jobs(self.root)], ['original'])
        merge.import_saved(self.root, 'merge', self.merge_spec())
        self.assertEqual({row['id'] for row in jobs.list_jobs(self.root)}, {'original', 'incoming'})

    def test_a26_index_sync_failure_leaves_merge_committed_and_can_be_retried(self):
        self.add_job(self.source, 'incoming')
        index_db.rebuild(self.root)
        for error in (sqlite3.OperationalError('busy'), KeyError('index input')):
            with self.subTest(error=error), patch.object(index_db, 'rebuild', side_effect=error):
                result = merge.import_saved(self.root, 'merge', self.merge_spec())
                self.assertIn(str(error), result['index_sync_warning'])
                self.assertEqual(jobs.open_job(self.root, 'incoming')['id'], 'incoming')
                self.assertEqual((self.root / '索引/.index-stale').read_bytes(), b'stale\n')
        self.assertEqual(merge.import_saved(self.root, 'merge', self.merge_spec())['copied'], 0)
        self.assertEqual([row['id'] for row in jobs.list_jobs(self.root)], ['incoming'])

    def test_r2_checkpoint_restore_marks_an_existing_index_stale(self):
        self.add_job(self.root, 'original')
        self.add_job(self.source, 'incoming')
        checkpoint = self.base / 'checkpoint'
        recovery.checkpoint(self.source, checkpoint)
        index_db.rebuild(self.root)
        self.assertEqual([row['id'] for row in jobs.list_jobs(self.root)], ['original'])
        self.assertEqual(recovery.restore(checkpoint, self.root)['status'], 'restored')
        self.assertEqual(jobs.open_job(self.root, 'incoming')['id'], 'incoming')
        self.assertEqual((self.root / '索引/.index-stale').read_bytes(), b'stale\n')

    def test_r2_authoritative_source_scan_rejects_a_hardlinked_relation(self):
        external = self.base / 'external.json'
        s.atomic(external, s.json_bytes({'id': 'outside'}))
        relation = self.root / '来源/关系/aa/relation.json'
        relation.parent.mkdir(parents=True)
        os.link(external, relation)
        with self.assertRaisesRegex(ValueError, 'hard-linked file forbidden'):
            legacy.source_records(self.root, authoritative=True)

    def test_r2_authoritative_source_scan_rejects_a_linked_shard(self):
        external = self.base / 'external'
        s.atomic(external / 'relation.json', s.json_bytes({'id': 'outside'}))
        shard = self.root / '来源/关系/aa'
        shard.parent.mkdir(parents=True)
        try:
            shard.symlink_to(external, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 1314:
                raise
            subprocess.run(['cmd', '/d', '/c', 'mklink', '/J', str(shard), str(external)],
                           check=True, capture_output=True)
        with self.assertRaisesRegex(ValueError, 'linked path forbidden'):
            legacy.source_records(self.root, authoritative=True)

    def test_a28_retry_reuses_authoritative_relation_after_index_write_fails(self):
        source = self.source / 'original.txt'
        s.atomic(source, b'original bytes')
        spec = [{'path': str(source), 'id': 'intake'}]
        index_db.rebuild(self.root)
        with patch.object(index_db, 'upsert_legacy_sources_batch', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                legacy.import_legacy(self.root, spec, reuse_existing=True)
        relations = list((self.root / '来源/关系').glob('*/*.json'))
        self.assertEqual(len(relations), 1)
        self.assertEqual(legacy.source_records(self.root), [])
        original = s.read_json(relations[0])
        row, = legacy.import_legacy(self.root, spec, reuse_existing=True)
        self.assertEqual(row['path'], original['path'])
        self.assertEqual(list((self.root / '来源/关系').glob('*/*.json')), relations)
        self.assertEqual([row['path'] for row in legacy.source_records(self.root)], [original['path']])

    def test_a29_preserve_retry_ignores_index_and_runtime_files_but_checks_business(self):
        self.add_job(self.source)
        index_db.rebuild(self.source)
        s.atomic(self.source / '索引/workspace.db-journal', b'journal')
        s.atomic(self.source / '索引/.index-stale', b'stale\n')
        s.atomic(self.source / '.finished/runtime.txt', b'runtime')
        spec = {**self.merge_spec(), 'mode': 'preserve-source'}
        row = merge.import_saved(self.root, 'preserved', spec)
        self.assertEqual(merge.import_saved(self.root, 'preserved', spec), row)
        data = self.root / row['data_path']
        self.assertFalse((data / '索引/workspace.db').exists())
        self.assertFalse((data / '索引/.index-stale').exists())
        self.assertFalse((data / '.save.lock').exists())
        s.atomic(self.source / '岗位/job/JD_原始.md', b'JD two')
        with self.assertRaises(s.Conflict):
            merge.import_saved(self.root, 'preserved', spec)

    def test_r2_preserve_locks_both_roots_in_the_merge_order(self):
        real_lock = s.lock
        copy_file = recovery.copy_file
        for source, target in ((self.source, self.root), (self.root, self.source)):
            with self.subTest(source=source.name):
                s.atomic(source / '主资料/fixture.md', b'fixture source')
                acquired = []

                @contextmanager
                def observe_lock(location, *args, **kwargs):
                    with real_lock(location, *args, **kwargs):
                        acquired.append(Path(location))
                        yield

                def copy_with_check(*args):
                    for location in (source, target):
                        with self.assertRaises(s.WorkspaceBusyError), real_lock(location, timeout=0):
                            self.fail('workspace write was possible during preserve')
                    return copy_file(*args)

                spec = {**self.merge_spec(source), 'mode': 'preserve-source'}
                with (patch.object(s, 'lock', side_effect=observe_lock),
                      patch.object(recovery, 'copy_file', side_effect=copy_with_check)):
                    merge.import_saved(target, source.name, spec)
                self.assertEqual(acquired, sorted((self.source, self.root)))

    def test_r2_preserve_rechecks_both_root_identities_under_the_locks(self):
        self.source.mkdir()
        self.root.mkdir()
        real_lock = s.lock
        spec = {**self.merge_spec(), 'mode': 'preserve-source'}
        for location in (self.source, self.root):
            with self.subTest(location=location.name):
                label = location / '资料身份.json'
                s.atomic(label, s.json_bytes({'kind': 'synthetic'}))

                @contextmanager
                def change_identity_before_lock(root, *args, **kwargs):
                    with real_lock(root, *args, **kwargs):
                        if Path(root) == location:
                            s.atomic(label, s.json_bytes({'kind': 'real'}))
                        yield

                with patch.object(s, 'lock', side_effect=change_identity_before_lock):
                    with self.assertRaisesRegex(ValueError, 'conflicts with'):
                        merge.import_saved(self.root, 'preserved', spec)
                self.assertEqual(s.read_json(label), {'kind': 'real'})
                self.assertFalse((self.root / '来源保存/preserved').exists())
                label.unlink()
