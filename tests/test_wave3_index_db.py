import json
import os
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter
from unittest.mock import patch

from resume_workflow import index_db, storage


class Wave3IndexDBTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write(self, rel, value):
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False)
        target.write_text(value, encoding='utf-8')
        return target

    def job(self, job_id, *, bucket=None, jd='Python', notes=None, **metadata):
        base = f'岗位/批次/{bucket}/{job_id}' if bucket else f'岗位/{job_id}'
        jd_rel = f'{base}/JD_原始.md' if jd is not None else None
        if jd_rel:
            self.write(jd_rel, jd)
        if notes is not None:
            self.write(f'{base}/备注.md', notes)
        return self.write(f'{base}/岗位.json', {
            'id': job_id, 'jd': jd_rel, 'jd_status': '全文' if jd_rel else 'UNKNOWN',
            'availability': 'active', 'eligibility': 'UNKNOWN',
            'legacy': {'company': 'Straße', 'job_title': '工程师', **metadata},
        })

    def sql(self, statement, values=()):
        with closing(sqlite3.connect(index_db.db_path(self.root))) as connection:
            with connection:
                return connection.execute(statement, values).fetchall()

    def test_schema_and_meta_contract(self):
        summary = index_db.rebuild(self.root, full=True)
        self.assertEqual(index_db.db_path(self.root), self.root / '索引/workspace.db')
        self.assertEqual(summary['mode'], 'full')
        self.assertEqual(summary['schema_version'], '2')
        self.assertGreaterEqual(summary['elapsed_ms'], 0)
        tables = {
            'meta': 'key value',
            'jobs': ('id rel_dir json_rel jd_rel company title batch cohort batch_status locations '
                     'jd_status missing_fields_json availability eligibility has_custom_notes mtime_ns file_size'),
            'jobs_fts': 'id company title locations jd_text',
            'screening_gates': 'case_id job_id stage event_id basis gate coverage logic_result is_selected',
            'tasks': 'id job_id purpose author current_revision delivered_count latest_pdf_rel mtime_ns',
            'deliveries': 'task_id revision reg_rel pdf_rel state',
            'legacy_sources': 'identity legacy_id role mode rel_path original relation_rel state',
            'legacy_records': 'id kind actor recorded_at job_id task_id state company job_title platform mtime_ns file_size',
        }
        for table, column_names in tables.items():
            with self.subTest(table=table):
                self.assertEqual([r[1] for r in self.sql(f'PRAGMA table_info({table})')], column_names.split())
        indexes = {name for name, in self.sql("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertTrue({
            'idx_jobs_company', 'idx_jobs_batch', 'idx_jobs_jd_status', 'idx_jobs_availability',
            'idx_gates_job', 'idx_tasks_job', 'idx_legacy_sources_legacy_id', 'idx_legacy_sources_path',
            'idx_legacy_records_kind', 'idx_legacy_records_job',
        }.issubset(indexes))
        self.assertEqual(self.sql('PRAGMA journal_mode'), [('wal',)])
        self.assertEqual(self.sql("SELECT id FROM jobs_fts WHERE jobs_fts MATCH '数据分析'"), [])
        meta = dict(self.sql('SELECT key, value FROM meta'))
        self.assertEqual(meta['schema_version'], '2')
        self.assertEqual(meta['data_root'], str(self.root.absolute()))
        self.assertEqual(meta['built_at'], summary['built_at'])
        self.assertIsNotNone(datetime.fromisoformat(meta['built_at']).tzinfo)
        self.assertEqual(summary['counts'], dict.fromkeys(tables.keys() - {'meta'}, 0))

    def test_dual_layout_notes_and_list_filters(self):
        self.job('flat-1', locations=['北京', '上海'], jd_missing_fields=['资格'])
        self.job('bucket-1', bucket='2026-fall', notes='  # Notes\n ', eligibility='UNKNOWN')
        self.job('company-signal-2', notes='# Notes\n已核实', ingest={'source_package': '2026-fall'})
        index_db.rebuild(self.root)
        for job_id, base in [('flat-1', '岗位/flat-1'), ('bucket-1', '岗位/批次/2026-fall/bucket-1')]:
            self.assertEqual(index_db.get_job_path(self.root, job_id), {
                'id': job_id, 'rel_dir': base, 'json_rel': f'{base}/岗位.json', 'jd_rel': f'{base}/JD_原始.md',
            })
        self.assertIsNone(index_db.get_job_path(self.root, 'absent'))
        rows = index_db.query_jobs(self.root)
        self.assertEqual({row['id']: row['has_custom_notes'] for row in rows},
                         {'bucket-1': 0, 'company-signal-2': 1, 'flat-1': 0})
        self.assertEqual(rows[2]['locations'], ['北京', '上海'])
        self.assertEqual(rows[2]['missing_fields'], ['资格'])
        self.assertEqual([r['id'] for r in index_db.query_jobs(
            self.root, company='STRASSE', batch='FALL', jd_status='全文', availability='active',
        )], ['bucket-1', 'company-signal-2'])
        self.assertEqual([r['id'] for r in index_db.query_jobs(self.root, company='SIGNAL')], [])
        self.assertEqual([r['id'] for r in index_db.query_jobs(self.root, batch='FLAT')], ['flat-1'])
        self.assertEqual(index_db.query_jobs(self.root, jd_status='全'), [])
        self.assertEqual([r['id'] for r in index_db.query_jobs(self.root, offset=1, limit=1)], ['company-signal-2'])

    def test_incremental_rebuild_updates_and_deletes_without_reparsing_unchanged_json(self):
        self.job('a', jd='obsolete')
        removed = self.job('removed', jd='ghostword')
        stable = self.job('stable', jd='keepword')
        index_db.rebuild(self.root)
        changed = self.job('a', jd='newword', job_title='更新后')
        removed.unlink()
        added = self.job('new', bucket='2026-fall', jd='addedword')
        with patch.object(storage, 'read_json', wraps=storage.read_json) as read:
            result = index_db.rebuild(self.root, full=False)
        self.assertEqual({call.args[0] for call in read.call_args_list}, {added, changed})
        self.assertNotIn(stable, {call.args[0] for call in read.call_args_list})
        self.assertEqual(result['counts']['jobs'], 3)
        self.assertEqual(result['counts']['jobs_fts'], 3)
        self.assertEqual(result['mode'], 'incremental')
        for term in ('obsolete', 'ghostword'):
            self.assertEqual(index_db.search_jobs_fts(self.root, term), [])
        self.assertEqual([r['title'] for r in index_db.search_jobs_fts(self.root, 'newword')], ['更新后'])
        self.assertEqual([r['id'] for r in index_db.query_jobs(self.root)], ['a', 'new', 'stable'])

    def test_incremental_rebuild_tracks_jd_and_notes_independently(self):
        self.job('edited', jd='previousword')
        index_db.rebuild(self.root)
        jd = self.write('岗位/edited/JD_原始.md', 'nextword')
        self.write('岗位/edited/备注.md', '实质备注')
        with patch.object(storage, 'read_json', wraps=storage.read_json) as read:
            index_db.rebuild(self.root)
        read.assert_not_called()
        self.assertEqual(index_db.query_jobs(self.root)[0]['has_custom_notes'], 1)
        self.assertEqual(index_db.search_jobs_fts(self.root, 'previousword'), [])
        self.assertEqual([r['id'] for r in index_db.search_jobs_fts(self.root, 'nextword')], ['edited'])
        jd.write_bytes(b'\xff\xfe\x80')
        index_db.rebuild(self.root)
        self.assertEqual(index_db.search_jobs_fts(self.root, 'nextword'), [])
        jd.unlink()
        (self.root / '岗位/edited/备注.md').unlink()
        index_db.rebuild(self.root)
        self.assertEqual(index_db.query_jobs(self.root)[0]['has_custom_notes'], 0)
        self.assertEqual(self.sql('SELECT jd_text FROM jobs_fts'), [('',)])

    def test_query_auto_rebuilds_equivalently_after_db_deletion(self):
        self.job('dated', bucket='2026', jd='产品运营', locations='北京、广州')
        self.job('listing', jd=None, notes='联系招聘方')
        index_db.rebuild(self.root)
        before = index_db.query_jobs(self.root)
        for suffix in ('', '-wal', '-shm'):
            Path(str(index_db.db_path(self.root)) + suffix).unlink(missing_ok=True)
        self.assertEqual(index_db.query_jobs(self.root), before)
        self.assertEqual([r['id'] for r in index_db.query_jobs(self.root, q='产品运营')], ['dated'])

    def test_ensure_repairs_schema_version_missing_schema_and_corrupt_file(self):
        self.job('file-backed')
        database = index_db.ensure_index(self.root)
        self.sql("UPDATE meta SET value='old' WHERE key='schema_version'")
        self.assertTrue(index_db.index_status(self.root)['stale'])
        self.assertEqual(index_db.ensure_index(self.root), database)
        self.assertEqual(dict(self.sql('SELECT key, value FROM meta'))['schema_version'], '2')
        self.sql('DROP TABLE jobs_fts')
        self.assertEqual(index_db.index_status(self.root)['stale'], True)
        self.assertEqual(index_db.query_jobs(self.root)[0]['id'], 'file-backed')
        database.write_bytes(b'not a SQLite file')
        self.assertTrue(index_db.index_status(self.root)['stale'])
        self.assertEqual(index_db.ensure_index(self.root), database)
        self.assertEqual(index_db.query_jobs(self.root)[0]['id'], 'file-backed')

    def test_ensure_repairs_incompatible_v1_tables_and_indexes(self):
        self.job('file-backed')
        database = index_db.ensure_index(self.root)
        self.sql('DROP INDEX idx_jobs_company')
        self.assertTrue(index_db.index_status(self.root)['stale'])
        self.assertEqual(index_db.ensure_index(self.root), database)
        self.assertEqual(self.sql("SELECT name FROM sqlite_master WHERE name='idx_jobs_company'"),
                         [('idx_jobs_company',)])
        self.sql('ALTER TABLE jobs RENAME COLUMN title TO invalid_title')
        self.assertEqual(index_db.query_jobs(self.root)[0]['title'], '工程师')

    def test_ensure_repairs_damage_outside_meta(self):
        self.job('file-backed')
        database = index_db.ensure_index(self.root)
        page_size, = self.sql('PRAGMA page_size')[0]
        jobs_page, = self.sql("SELECT rootpage FROM sqlite_master WHERE name='jobs'")[0]
        with database.open('r+b') as handle:
            handle.seek((jobs_page - 1) * page_size)
            handle.write(b'\x00')
        self.assertEqual(index_db.ensure_index(self.root), database)
        self.assertEqual(self.sql('PRAGMA quick_check'), [('ok',)])
        self.assertEqual(self.sql('SELECT id FROM jobs'), [('file-backed',)])

    def test_index_status_does_not_create_db_or_sidecars(self):
        absent = index_db.index_status(self.root)
        self.assertFalse(absent['exists'])
        self.assertTrue(absent['stale'])
        self.assertFalse((self.root / '索引').exists())
        self.job('present')
        index_db.rebuild(self.root)
        p = index_db.db_path(self.root)
        before = {f.name: (f.stat().st_mtime_ns, f.stat().st_size) for f in p.parent.iterdir()}
        current = index_db.index_status(self.root)
        self.assertTrue(current['exists'])
        self.assertFalse(current['stale'])
        self.assertEqual(current['size_bytes'], p.stat().st_size)
        self.assertEqual(current['counts']['jobs'], 1)
        self.assertEqual({f.name: (f.stat().st_mtime_ns, f.stat().st_size) for f in p.parent.iterdir()}, before)

    def test_stale_marker_survives_failed_rebuild_and_ensure_repairs_index(self):
        self.job('before')
        db = index_db.ensure_index(self.root)
        self.job('after')
        index_db.mark_stale(self.root, reason='fixture invalidation')
        marker = self.root / index_db.STALE_MARKER_REL
        before = marker.read_bytes()
        self.assertTrue(index_db.index_status(self.root)['stale'])
        self.assertIsNone(index_db.get_job_path(self.root, 'before'))
        self.assertIsNone(index_db.query_jobs(self.root, allow_rebuild=False))
        with (patch.object(storage, 'read_json', side_effect=ValueError('fixture unreadable source')),
              self.assertRaisesRegex(ValueError, 'fixture unreadable source')):
            index_db.ensure_index(self.root)
        self.assertEqual(marker.read_bytes(), before)
        self.assertEqual(index_db.ensure_index(self.root), db)
        self.assertFalse(marker.exists())
        self.assertFalse(index_db.index_status(self.root)['stale'])
        self.assertEqual([row['id'] for row in index_db.query_jobs(self.root)], ['after', 'before'])

    def test_rebuild_syncs_tasks_deliveries_screening_sources_and_records(self):
        self.job('j')
        task = self.write('任务/t/任务.json', {
            'id': 't', 'job_id': 'j', 'purpose': 'resume', 'author': 'author', 'current_revision': 'r1',
        })
        reg = self.write('交付/t/r1/登记.json', {'task': 't', 'revision': 'r1', 'state': 'delivered'})
        pdf = self.write('交付/t/r1/resume.pdf', 'synthetic PDF')
        screen = self.write('筛选/c/记录.json', {
            'id': 'c', 'events': [{'id': 'earlier', 'job_id': 'j', 'stage': 'qualification', 'gate': 'FAIL'}],
            'selections': [{'jobs': []}, {'jobs': ['j']}],
        })
        event = self.write('筛选/c/事件/001.json', {'events': [
            {'id': 'latest', 'job_id': 'j', 'stage': 'qualification', 'basis': 'current',
             'gate': 'PASS', 'coverage': 'complete', 'logic_result': 'PASS'},
            {'id': 'matching-1', 'job_id': 'j', 'stage': 'matching', 'basis': 'historical'},
        ]})
        aggregate = self.write('来源/来源关系.json', [{
            'identity': 'old', 'legacy_id': 'batch', 'path': '09_岗位池/清单.json',
            'mode': 'in-place', 'original': 'old trace',
        }])
        rel1 = '来源/关系/01/one.json'
        relation = self.write(rel1, {
            'identity': 'shared', 'legacy_id': 'batch', 'path': '来源/shared/one.md',
            'relation': rel1, 'role': 'original', 'state': 'complete',
        })
        self.write('来源/关系/02/two.json', {
            'identity': 'shared', 'legacy_id': 'batch', 'path': '来源/shared/two.md',
            'relation': '来源/关系/02/two.json', 'role': 'original', 'state': 'complete',
        })
        record = self.write('业务记录/history/当前.json', {
            'id': 'history', 'kind': 'legacy-record', 'actor': 'intake', 'recorded_at': '2026-01-02',
            'data': {'job_id': 'j', 'task_id': 't', 'company': 'Example', 'position': 'Engineer',
                     'status': 'archived', 'platform': 'Moka', 'fields': {'投递状态': '已投递'}},
        })
        counts = index_db.rebuild(self.root)['counts']
        self.assertEqual(counts, {'jobs': 1, 'jobs_fts': 1, 'screening_gates': 2, 'tasks': 1,
                                  'deliveries': 1, 'legacy_sources': 3, 'legacy_records': 1})
        self.assertEqual(self.sql('SELECT job_id, current_revision, delivered_count, latest_pdf_rel FROM tasks'),
                         [('j', 'r1', 1, '交付/t/r1/resume.pdf')])
        self.assertEqual(self.sql('SELECT reg_rel, pdf_rel, state FROM deliveries'),
                         [('交付/t/r1/登记.json', '交付/t/r1/resume.pdf', 'delivered')])
        self.assertEqual(self.sql('SELECT stage, event_id, basis, gate, is_selected FROM screening_gates ORDER BY stage'),
                         [('matching', 'matching-1', 'historical', None, 1),
                          ('qualification', 'latest', 'current', 'PASS', 1)])
        sources = index_db.query_legacy_sources(self.root, legacy_id='batch')
        self.assertEqual({r['rel_path'] for r in sources}, {'09_岗位池/清单.json', '来源/shared/one.md', '来源/shared/two.md'})
        self.assertEqual(index_db.query_legacy_sources(self.root, mode='in-place')[0]['identity'], 'old')
        self.assertEqual(index_db.query_legacy_sources(self.root, rel_path='来源/shared/one.md')[0]['relation_rel'], rel1)
        row, = index_db.query_legacy_records(self.root, kind='legacy-record', job_id='j', task_id='t')
        self.assertEqual((row['id'], row['company'], row['job_title'], row['state'], row['platform']),
                         ('history', 'Example', 'Engineer', 'archived', 'Moka'))
        self.assertEqual(index_db.query_legacy_records(self.root, job_id='absent'), [])

        pdf.unlink()
        with patch.object(storage, 'read_json', wraps=storage.read_json) as read:
            index_db.rebuild(self.root)
        self.assertTrue({task, record}.isdisjoint(call.args[0] for call in read.call_args_list))
        self.assertEqual(self.sql('SELECT delivered_count, latest_pdf_rel FROM tasks'), [(1, None)])
        reg.unlink()
        relation.unlink()
        aggregate.unlink()
        record.write_text(json.dumps({'id': 'history', 'kind': 'legacy-record', 'data': {'job_id': 'new'}}),
                          encoding='utf-8')
        event.unlink()
        index_db.rebuild(self.root)
        self.assertEqual(self.sql('SELECT delivered_count, latest_pdf_rel FROM tasks'), [(0, None)])
        self.assertEqual(self.sql('SELECT event_id FROM screening_gates'), [('earlier',)])
        self.assertEqual(index_db.query_legacy_records(self.root, job_id='new')[0]['id'], 'history')
        self.assertEqual(len(index_db.query_legacy_sources(self.root)), 1)
        for path in (task, record, screen):
            path.unlink()
        final = index_db.rebuild(self.root)['counts']
        self.assertEqual((final['tasks'], final['legacy_records'], final['screening_gates']), (0, 0, 0))

    def test_write_apis_initialize_and_replace_rows_atomically(self):
        index_db.upsert_task(self.root, {'id': 't', 'job_id': 'one'}, mtime_ns=123)
        index_db.upsert_delivery(self.root, 't', 'r', '交付/t/r/登记.json', '交付/t/r/resume.pdf', 'delivered')
        self.assertEqual(self.sql('SELECT delivered_count, latest_pdf_rel FROM tasks'), [(1, '交付/t/r/resume.pdf')])
        index_db.upsert_screening_case(self.root, 'c', [
            {'job_id': 'one', 'stage': 'qualification', 'event_id': 'event', 'is_selected': True},
        ])
        with self.assertRaises(KeyError):
            index_db.upsert_screening_case(self.root, 'c', [{'job_id': 'one'}])
        self.assertEqual(self.sql('SELECT event_id, is_selected FROM screening_gates'), [('event', 1)])
        index_db.upsert_screening_case(self.root, 'c', [])
        self.assertEqual(self.sql('SELECT event_id FROM screening_gates'), [])
        index_db.upsert_legacy_sources_batch(self.root, [
            {'identity': 'src', 'legacy_id': 'x', 'rel_path': '来源/foo', 'state': 'written-unverified'},
        ])
        index_db.upsert_legacy_sources_batch(self.root, [
            {'identity': 'src', 'legacy_id': 'x', 'rel_path': '来源/foo', 'state': 'complete'},
        ])
        source, = index_db.query_legacy_sources(self.root, legacy_id='x')
        self.assertEqual(source['state'], 'complete')
        paths = {'rel_dir': '岗位/one', 'json_rel': '岗位/one/岗位.json'}
        index_db.upsert_job(self.root, {'id': 'one'}, jd_text='beforeword', **paths)
        with self.assertRaises(KeyError):
            index_db.upsert_jobs_batch(self.root, [
                {'job_row': {'id': 'one'}, 'jd_text': 'rollbackword', **paths},
                {'job_row': {}, **paths},
            ])
        self.assertEqual([r['id'] for r in index_db.search_jobs_fts(self.root, 'beforeword')], ['one'])
        self.assertEqual(index_db.search_jobs_fts(self.root, 'rollbackword'), [])
        index_db.upsert_job(self.root, {'id': 'one'}, jd_text='afterword', **paths)
        self.assertEqual(self.sql('SELECT count(*) FROM jobs_fts'), [(1,)])
        self.assertEqual(index_db.search_jobs_fts(self.root, 'beforeword'), [])
        self.assertEqual([r['id'] for r in index_db.search_jobs_fts(self.root, 'afterword')], ['one'])

    def test_incremental_rebuild_reconciles_write_inputs_with_source_json(self):
        file = self.job('file-backed', job_title='Source title')
        self.write('任务/t/任务.json', {'id': 't', 'author': 'Source author'})
        index_db.rebuild(self.root)
        index_db.upsert_job(self.root, {'id': 'file-backed', 'title': 'Cached title'},
                            rel_dir='岗位/file-backed', json_rel=file.relative_to(self.root).as_posix())
        index_db.upsert_task(self.root, {'id': 't', 'author': 'Cached author'})
        index_db.rebuild(self.root)
        self.assertEqual(index_db.query_jobs(self.root)[0]['title'], 'Source title')
        self.assertEqual(self.sql('SELECT author FROM tasks'), [('Source author',)])

    def test_upsert_delivery_repairs_all_registrations_and_missing_task(self):
        task_id = 't'
        self.write('任务/t/任务.json', {'id': task_id, 'author': 'Fixture author', 'current_revision': 'r2'})
        index_db.rebuild(self.root)
        for offset, revision in enumerate(('r1', 'r2')):
            base = f'交付/{task_id}/{revision}'
            registration = self.write(f'{base}/登记.json', {'task': task_id, 'state': 'delivered'})
            timestamp = 1_700_000_000 + offset
            os.utime(registration, (timestamp, timestamp))
            self.write(f'{base}/resume.pdf', 'synthetic PDF')
        self.sql("UPDATE tasks SET delivered_count=2 WHERE id='t'")
        for delete_task in (False, True):
            with self.subTest(delete_task=delete_task):
                self.sql("DELETE FROM deliveries WHERE task_id='t'")
                if delete_task:
                    self.sql("DELETE FROM tasks WHERE id='t'")
                index_db.upsert_delivery(self.root, task_id, 'r1', '交付/t/r1/登记.json', state='obsolete')
                self.assertEqual(self.sql('SELECT revision, pdf_rel, state FROM deliveries ORDER BY revision'), [
                    ('r1', '交付/t/r1/resume.pdf', 'delivered'), ('r2', '交付/t/r2/resume.pdf', 'delivered'),
                ])
                self.assertEqual(self.sql('SELECT author, current_revision, delivered_count, latest_pdf_rel FROM tasks'),
                                 [('Fixture author', 'r2', 2, '交付/t/r2/resume.pdf')])

    def test_concurrent_writers_can_initialize_one_empty_index(self):
        def add(job_number):
            job_id = f'job-{job_number}'
            rel_dir = f'岗位/{job_id}'
            start.wait()
            index_db.upsert_job(self.root, {'id': job_id}, rel_dir=rel_dir,
                                json_rel=f'{rel_dir}/岗位.json', jd_text='数据分析',
                                mtime_ns=1, file_size=1, has_custom_notes=False)

        start = Barrier(6)
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(add, range(6)))
        self.assertEqual([r['id'] for r in index_db.search_jobs_fts(self.root, '数据分析')],
                         [f'job-{n}' for n in range(6)])

    def test_rebuild_retries_when_delivery_is_saved_during_scan(self):
        rel = '交付/t/r1/登记.json'
        pdf_rel = '交付/t/r1/resume.pdf'
        registration = self.write(rel, {'task': 't', 'revision': 'r1', 'state': 'before'})
        read_json = storage.read_json
        saved = False

        def read_and_save(path):
            nonlocal saved
            row = read_json(path)
            if path == registration and not saved:
                with storage.lock(self.root):
                    storage.commit(self.root, {
                        rel: storage.json_bytes({**row, 'state': 'delivered'}),
                        pdf_rel: b'synthetic PDF',
                    })
                saved = True
            return row

        with patch.object(storage, 'read_json', side_effect=read_and_save):
            index_db.rebuild(self.root)
        self.assertEqual(self.sql('SELECT state, pdf_rel FROM deliveries'), [('delivered', pdf_rel)])

    def test_legacy_application_is_queryable_by_resume_task_id(self):
        self.write('业务记录/application/当前.json', {
            'id': 'application', 'kind': 'application', 'actor': 'tester',
            'data': {'resume_task_id': 't', 'job_id': 'j', 'status': 'draft'},
        })
        result = index_db.query_legacy_records(self.root, kind='application', task_id='t', job_id='j')
        self.assertEqual([r['id'] for r in result], ['application'])

    def test_fts_literal_punctuation_short_cjk_and_multiple_terms(self):
        self.job('dev-role', jd='数据分析 C++ AI/ML foo-bar quoted 产品运营', locations=['北京市'])
        self.job('different', jd='数据分析 and product operations')
        self.job('lookalike', jd='C-- AI-ML foo:bar')
        for term in ('C++', 'AI/ML', 'foo-bar', '"quoted"', '数据分析 产品运营', ': 产品运营', '北京'):
            with self.subTest(term=term):
                self.assertEqual([r['id'] for r in index_db.search_jobs_fts(self.root, term)], ['dev-role'])
        self.assertEqual([r['id'] for r in index_db.query_jobs(self.root, q='数据分析', limit=1, offset=1)],
                         ['different'])
        self.assertEqual(index_db.query_jobs(self.root, q='%"_'), [])

    def test_chinese_queries_execute_fts_match(self):
        self.job('match', jd='负责数据分析和产品运营')
        index_db.rebuild(self.root)
        statements = []
        connect = sqlite3.connect

        def trace_connection(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connection.set_trace_callback(statements.append)
            return connection

        with patch.object(sqlite3, 'connect', side_effect=trace_connection):
            self.assertEqual([r['id'] for r in index_db.search_jobs_fts(self.root, '数据分析')], ['match'])
            self.assertEqual([r['id'] for r in index_db.query_jobs(self.root, q='产品运营')], ['match'])
        matches = [statement for statement in statements if 'jobs_fts MATCH' in statement]
        self.assertEqual(len(matches), 2)
        self.assertIn('数据分析', matches[0])
        self.assertIn('产品运营', matches[1])

    def test_10000_jobs_query_benchmark(self):
        def item(number):
            job_id = f'synthetic-{number:05d}'
            base = f'岗位/批次/2026-fall/{job_id}'
            return {
                'job_row': {
                    'id': job_id, 'company': 'Benchmark Corp' if number % 101 == 0 else 'Other',
                    'batch': '2026-fall' if number % 2 == 0 else '2026-spring',
                    'jd_status': '部分' if number % 3 == 0 else '全文',
                },
                'rel_dir': base, 'json_rel': f'{base}/岗位.json', 'mtime_ns': 1, 'file_size': 1,
                'has_custom_notes': False,
                'jd_text': ('负责数据分析与统计' if number % 100 == 0 else
                            '负责产品运营与迭代' if number % 100 == 1 else '负责常规业务'),
            }

        index_db.upsert_jobs_batch(self.root, (item(i) for i in range(10_000)))
        self.assertEqual(index_db.index_status(self.root)['counts']['jobs_fts'], 10_000)
        operations = [
            ('filtered query', lambda: index_db.query_jobs(
                self.root, company='benchmark', batch='fall', jd_status='全文'), 33),
            ('FTS5 数据分析', lambda: index_db.search_jobs_fts(self.root, '数据分析'), 100),
            ('query_jobs 产品运营', lambda: index_db.query_jobs(self.root, q='产品运营'), 100),
        ]
        for name, operation, expected in operations:
            with self.subTest(operation=name):
                start = perf_counter()
                rows = operation()
                elapsed = (perf_counter() - start) * 1000
                print(f'\n10,000 jobs | {name} | {elapsed:.2f} ms', flush=True)
                self.assertEqual(len(rows), expected)
                self.assertLess(elapsed, 50)


if __name__ == '__main__':
    unittest.main()
