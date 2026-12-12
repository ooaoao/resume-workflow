import csv
import json
import os
import sqlite3
import stat
import subprocess
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from resume_workflow import doctor, evidence, index_db, ingest, jobs, screening, tasks


class IndexJobsScreeningRegressionTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'workspace'

    def write(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        return path

    def write_json(self, path, data, *, ascii_only=False):
        return self.write(path, json.dumps(data, ensure_ascii=ascii_only))

    def job(self, job_id, **metadata):
        return jobs.import_job(self.root, job_id, None, metadata, batch='fixture-batch')

    def sql(self, statement):
        with closing(sqlite3.connect(index_db.db_path(self.root))) as conn, conn:
            return conn.execute(statement).fetchall()

    def make_file_readonly(self, path):
        mode = stat.S_IMODE(path.stat().st_mode)
        path.chmod(stat.S_IREAD)
        self.addCleanup(path.chmod, mode)

    def test_queries_work_with_readonly_database_and_no_sidecars(self):
        self.job('fixture-job')
        index_db.rebuild(self.root)
        index_db.upsert_legacy_sources_batch(self.root, [
            {'identity': 'fixture-source', 'legacy_id': 'fixture-batch', 'rel_path': '来源/fixture.md'},
        ])
        self.sql("INSERT INTO legacy_records (id, kind, mtime_ns, file_size) "
                 "VALUES ('fixture-record', 'fixture-kind', 0, 0)")
        db = index_db.db_path(self.root)
        self.assertEqual(list(db.parent.iterdir()), [db])
        self.make_file_readonly(db)
        original = db.stat()
        with patch.object(index_db, 'rebuild', side_effect=AssertionError('unexpected rebuild')):
            self.assertEqual(index_db.query_jobs(self.root)[0]['id'], 'fixture-job')
            self.assertEqual(index_db.get_job_path(self.root, 'fixture-job')['id'], 'fixture-job')
            self.assertEqual(index_db.query_legacy_sources(self.root)[0]['identity'], 'fixture-source')
            self.assertEqual(index_db.query_legacy_records(self.root)[0]['id'], 'fixture-record')
            self.assertEqual(jobs.list_jobs(self.root, summary=True)[0]['id'], 'fixture-job')
            self.assertEqual(index_db.ensure_index(self.root), db)
        self.assertEqual(list(db.parent.iterdir()), [db])
        self.assertEqual(db.stat().st_mtime_ns, original.st_mtime_ns)

    @unittest.skipUnless(os.name == 'nt', 'requires Windows directory ACLs')
    def test_windows_readonly_index_directory_needs_no_sidecars(self):
        self.job('fixture-job')
        index_db.rebuild(self.root)
        db = index_db.db_path(self.root)
        self.assertEqual(list(db.parent.iterdir()), [db])
        sid = next(csv.reader([subprocess.check_output(
            ['whoami', '/user', '/fo', 'csv', '/nh'], text=True,
        ).strip()]))[1]
        principal = '*' + sid
        subprocess.run(
            ['icacls', str(db.parent), '/deny', f'{principal}:(WD)'],
            check=True, capture_output=True,
        )
        self.addCleanup(subprocess.run, ['icacls', str(db.parent), '/remove:d', principal],
                        check=True, capture_output=True)
        with self.assertRaises(PermissionError):
            (db.parent / 'write-probe').touch()
        self.assertEqual(index_db.query_jobs(self.root)[0]['id'], 'fixture-job')
        self.assertEqual(index_db.get_job_path(self.root, 'fixture-job')['id'], 'fixture-job')
        self.assertEqual(index_db.query_legacy_sources(self.root), [])
        self.assertEqual(index_db.query_legacy_records(self.root), [])
        self.assertEqual(list(db.parent.iterdir()), [db])

    def test_strict_readers_leave_live_wal_sidecars_untouched(self):
        self.job('fixture-job')
        index_db.rebuild(self.root)
        db = index_db.db_path(self.root)
        checkpoint_meta = index_db.index_status(self.root)['meta']
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE jobs SET company='WAL Fixture' WHERE id='fixture-job'")
            conn.execute("UPDATE meta SET value='live fixture' WHERE key='built_at'")
            conn.commit()
            wal = db.with_name(db.name + '-wal')
            shm = db.with_name(db.name + '-shm')
            self.assertGreater(wal.stat().st_size, 0)
            before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (db, wal, shm)}
            with (patch.object(index_db, 'rebuild', side_effect=AssertionError('unexpected rebuild')),
                  patch.object(sqlite3, 'connect', wraps=sqlite3.connect) as connect):
                self.assertIsNone(index_db.query_jobs(self.root, allow_rebuild=False))
                self.assertIsNone(index_db.get_job_path(self.root, 'fixture-job'))
                self.assertEqual(jobs.job_dir_rel(self.root, 'fixture-job'), '岗位/批次/fixture-batch/fixture-job')
                self.assertEqual(jobs.open_job(self.root, 'fixture-job')['id'], 'fixture-job')
                connect.assert_not_called()
                status = index_db.index_status(self.root)
                connect.assert_called_once()
                self.assertIn('?mode=ro&immutable=1', connect.call_args.args[0])
            self.assertTrue(status['stale'])
            self.assertNotIn('error', status)
            self.assertEqual(status['meta'], checkpoint_meta)
            self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before}, before)
            self.assertEqual(index_db.query_jobs(self.root, company='wal fixture')[0]['id'], 'fixture-job')

    def test_readonly_locator_falls_back_for_missing_incompatible_or_unopenable_index(self):
        row = self.job('fixture-job')
        expected = '岗位/批次/fixture-batch/fixture-job'
        ref = {'kind': 'job', 'id': row['id'], 'fields': ['jd_status']}

        def verify_readers():
            self.assertIsNone(index_db.get_job_path(self.root, row['id']))
            self.assertEqual(jobs.job_dir_rel(self.root, row['id']), expected)
            self.assertEqual(jobs.open_job(self.root, row['id']), {'availability': 'UNKNOWN', **row})
            self.assertEqual(jobs.overview(self.root, row['id'])['job']['id'], row['id'])
            self.assertEqual(evidence.value(self.root, ref, readonly=True), {'jd_status': 'UNKNOWN'})

        with patch.object(index_db, 'rebuild', side_effect=AssertionError('unexpected rebuild')):
            verify_readers()
            self.assertFalse(index_db.db_path(self.root).exists())
        index_db.rebuild(self.root)
        self.sql("UPDATE meta SET value='old' WHERE key='schema_version'")
        with patch.object(index_db, 'rebuild', side_effect=AssertionError('unexpected rebuild')):
            verify_readers()
        self.assertTrue(index_db.index_status(self.root)['stale'])
        self.assertEqual(jobs.list_jobs(self.root, summary=True)[0]['id'], row['id'])
        self.assertFalse(index_db.index_status(self.root)['stale'])
        with (patch.object(index_db.sqlite3, 'connect', side_effect=sqlite3.OperationalError('read failure')),
              patch.object(index_db, 'rebuild', side_effect=AssertionError('unexpected rebuild'))):
            verify_readers()

    def test_full_batch_and_per_job_declarations_both_respect_missing_fields(self):
        source = self.root.parent / 'source'
        for job_id, missing, declaration in (
            ('batch-fallback', [' requirements '], {}),
            ('per-job', ['requirements'], {'content_completeness': 'complete'}),
            ('complete', ['none'], {}),
        ):
            data = {
                'job_id': job_id, 'job_title': 'Fixture role', 'company': 'Fixture employer',
                'source_url': f'https://example.com/jobs/{job_id}',
                'raw_description': 'Fixture duties.', 'source_visible_text': 'Fixture duties.',
                'missing_fields': missing, **declaration,
            }
            header = '\n'.join(f'{key}: {json.dumps(value)}' for key, value in data.items())
            self.write(source / 'jobs' / f'{job_id}.md', f'---\n{header}\n---\nFixture duties.\n')
        result = ingest.standardized(self.root, source, jd_status='全文')
        rows = {row['id']: row for row in result['jobs']}
        self.assertEqual({c['id'] for c in result['completeness_conflicts']}, {'batch-fallback', 'per-job'})
        for job_id in ('batch-fallback', 'per-job'):
            with self.subTest(job_id=job_id):
                self.assertEqual(rows[job_id]['jd_status'], '部分')
                self.assertIn('missing_fields', rows[job_id]['completeness_conflict']['resolution'])
                saved = jobs.open_job(self.root, job_id)
                self.assertEqual(saved['jd_status'], '部分')
                self.assertEqual(saved['missing_fields'], ['requirements'])
                self.assertIn('missing_fields', saved['legacy']['ingest']['jd_status_source'])
        self.assertEqual(rows['complete']['jd_status'], '全文')

    def test_standardized_ingest_invalidates_index_when_batch_sync_fails(self):
        source = self.root.parent / 'source'
        for job_id in ('first', 'second'):
            data = {'job_id': job_id, 'job_title': 'Fixture role', 'company': 'Fixture employer',
                    'source_url': f'https://example.com/jobs/{job_id}',
                    'raw_description': 'Fixture duties.', 'source_visible_text': 'Fixture duties.'}
            header = '\n'.join(f'{key}: {json.dumps(value)}' for key, value in data.items())
            self.write(source / 'jobs' / f'{job_id}.md', f'---\n{header}\n---\nFixture duties.\n')
        for error in (sqlite3.OperationalError, OSError, ValueError):
            with self.subTest(error=error):
                root = self.root / error.__name__
                index_db.rebuild(root)
                with patch.object(index_db, 'upsert_jobs_batch', side_effect=error('fixture sync failure')):
                    result = ingest.standardized(root, source, jd_status='全文')
                self.assertEqual(result['created'], 2)
                self.assertIn(error.__name__, result['index_sync_warning'])
                marker = root / index_db.STALE_MARKER_REL
                self.assertTrue(marker.is_file())
                self.assertTrue(index_db.index_status(root)['stale'])
                self.assertIsNone(index_db.query_jobs(root, allow_rebuild=False))
                self.assertEqual(jobs.open_job(root, 'second')['id'], 'second')
                self.assertEqual([row['id'] for row in jobs.list_jobs(root, summary=True)], ['first', 'second'])
                self.assertFalse(marker.exists())
                self.assertFalse(index_db.index_status(root)['stale'])

    def test_historical_mislabeled_full_jds_cannot_pass_full_text_gate(self):
        jd = self.write(self.root.parent / 'jd.md', 'Fixture duties.')
        fixtures = (
            ('top-gap', {'missing_fields': ['duties'], 'legacy': {}}, ['duties']),
            ('legacy-gap', {'missing_fields': [], 'legacy': {'jd_missing_fields': ['requirements']}}, []),
            ('updated-gap', {'missing_fields': ['outdated'], 'last_update': {'actor': 'fixture'},
                             'legacy': {'jd_missing_fields': ['current']}}, ['current']),
            ('updated-clear', {'missing_fields': ['outdated'], 'last_update': {'actor': 'fixture'},
                               'legacy': {'jd_missing_fields': []}}, []),
        )
        for job_id, metadata, expected in fixtures:
            row = jobs.import_job(self.root, job_id, jd, {'jd_status': '全文'})
            file = self.write_json(self.root / f'岗位/{job_id}/岗位.json', {**row, **metadata})
            with self.subTest(job_id=job_id):
                self.assertEqual(jobs.open_job(self.root, job_id)['jd_status'], '部分')
                with self.assertRaisesRegex(ValueError, '全文JD'):
                    tasks.create_task(self.root, f'task-{job_id}', job_id, 'fixture')
                summary = jobs.overview(self.root, job_id)['job']
                self.assertEqual((summary['jd_status'], summary['missing_fields']), ('部分', expected))
                self.assertEqual(json.loads(file.read_text(encoding='utf-8'))['jd_status'], '全文')
        self.assertEqual(jobs.list_jobs(self.root, summary=True, jd_status='全文'), [])
        self.assertEqual({row['id']: row['missing_fields'] for row in jobs.list_jobs(self.root, summary=True)},
                         {job_id: expected for job_id, _, expected in fixtures})
        self.assertTrue(all(row['jd_status'] == '部分' for row in jobs.list_jobs(self.root)))
        report = doctor.diagnose(self.root)['jobs']
        self.assertEqual(report['jd_status']['部分'], len(fixtures))
        self.assertEqual({row['id']: row['declared_jd_status'] for row in report['with_missing_fields']},
                         {job_id: '全文' for job_id, _, _ in fixtures})

    def test_import_and_update_return_committed_rows_on_index_sync_errors(self):
        index_db.rebuild(self.root)
        with patch.object(index_db, 'upsert_job', side_effect=sqlite3.OperationalError('database is locked')):
            imported = self.job('fixture-job', company='Fixture employer')
        self.assertIn('index rebuild', imported.pop('index_sync_warning'))
        imported = {'availability': 'UNKNOWN', **imported}
        self.assertEqual(jobs.open_job(self.root, 'fixture-job'), imported)
        with patch.object(index_db, 'upsert_job', side_effect=PermissionError('index is read-only')):
            updated = jobs.update(self.root, 'fixture-job', {
                'base': imported, 'actor': 'fixture', 'availability': 'closed',
            })
        self.assertIn('index rebuild', updated['index_sync_warning'])
        stored = dict(updated)
        stored.pop('index_sync_warning')
        self.assertEqual(jobs.open_job(self.root, 'fixture-job'), stored)
        self.assertEqual(updated['availability'], 'closed')
        self.assertEqual(jobs.update(self.root, 'fixture-job', {
            'base': updated, 'actor': 'fixture', 'availability': 'active',
        })['availability'], 'active')
        index_db.rebuild(self.root)
        self.assertEqual(jobs.list_jobs(self.root, summary=True)[0]['availability'], 'active')

    def test_pool_returns_committed_rows_on_batch_index_sync_error(self):
        pool = self.write_json(self.root.parent / 'pool' / 'fixture.json', {
            'batch': 'fixture', 'positions': [{'seq': 1}, {'seq': 2}],
        })
        index_db.rebuild(self.root)
        with patch.object(index_db, 'upsert_jobs_batch', side_effect=PermissionError('index is read-only')):
            rows = jobs.import_pool(self.root, pool)
        self.assertEqual([row['id'] for row in rows], ['fixture--1', 'fixture--2'])
        for row in rows:
            self.assertIn('index rebuild', row.pop('index_sync_warning'))
            self.assertEqual(jobs.open_job(self.root, row['id']), {'availability': 'UNKNOWN', **row})
        self.assertEqual(len(index_db.query_legacy_sources(self.root)), 1)

    @unittest.skipUnless(os.name == 'nt', 'requires Windows read-only file attributes')
    def test_pool_preserves_source_archive_when_database_file_is_readonly(self):
        pool = self.write_json(self.root.parent / 'pool' / 'fixture.json', {
            'batch': 'fixture', 'positions': [{'seq': 1}],
        })
        index_db.rebuild(self.root)
        self.make_file_readonly(index_db.db_path(self.root))
        row, = jobs.import_pool(self.root, pool)
        self.assertIn('index rebuild', row.pop('index_sync_warning'))
        self.assertEqual(jobs.open_job(self.root, row['id']), {'availability': 'UNKNOWN', **row})
        relation, = (self.root / '来源/关系').glob('*/*.json')
        archived = json.loads(relation.read_text(encoding='utf-8'))
        self.assertEqual(archived['state'], 'complete')
        self.assertEqual((self.root / archived['path']).read_bytes(), pool.read_bytes())

    def test_pool_archives_source_when_index_cannot_be_opened(self):
        pool = self.write_json(self.root.parent / 'pool' / 'fixture.json', {
            'batch': 'fixture', 'positions': [{'seq': 1}],
        })
        index_db.rebuild(self.root)
        with patch.object(index_db.sqlite3, 'connect', side_effect=sqlite3.OperationalError('cannot open')):
            row, = jobs.import_pool(self.root, pool)
        self.assertIn('index rebuild', row['index_sync_warning'])
        relation, = (self.root / '来源/关系').glob('*/*.json')
        archived = json.loads(relation.read_text(encoding='utf-8'))
        self.assertEqual((self.root / archived['path']).read_bytes(), pool.read_bytes())

    def test_pool_retry_reuses_archive_and_syncs_missing_index_rows(self):
        pool = self.write_json(self.root.parent / 'pool' / 'fixture.json', {
            'batch': 'fixture', 'positions': [{'seq': 1}],
        })
        index_db.rebuild(self.root)
        real_connect = sqlite3.connect

        def allow_index_reads_only(database, **kwargs):
            if 'mode=rwc' in database:
                raise PermissionError('index write unavailable')
            return real_connect(database, **kwargs)

        with patch.object(index_db.sqlite3, 'connect', side_effect=allow_index_reads_only):
            row, = jobs.import_pool(self.root, pool)
        self.assertIn('index rebuild', row['index_sync_warning'])
        archive_relations = self.root / '来源/关系'
        relation, = archive_relations.glob('*/*.json')
        self.assertEqual(index_db.query_legacy_sources(self.root), [])
        row, = jobs.import_pool(self.root, pool)
        self.assertNotIn('index_sync_warning', row)
        self.assertEqual(list(archive_relations.glob('*/*.json')), [relation])
        indexed, = index_db.query_legacy_sources(self.root)
        self.assertEqual(indexed['relation_rel'], relation.relative_to(self.root).as_posix())

    def test_company_filter_ignores_id_while_batch_filter_still_matches_it(self):
        self.job('target employer-suffix', company='Fixture Employer')
        self.job('fixture-id', company='Target Employer')
        company = jobs.list_jobs(self.root, company='TARGET EMPLOYER', summary=True)
        self.assertEqual([row['id'] for row in company], ['fixture-id'])
        batch = jobs.list_jobs(self.root, batch='TARGET EMPLOYER', summary=True)
        self.assertEqual([row['id'] for row in batch], ['target employer-suffix'])

    def test_missing_fields_updates_are_normalized_in_files_and_index(self):
        self.job('fixture-job', jd_missing_fields=['old'])
        row = jobs.open_job(self.root, 'fixture-job')
        index_db.rebuild(self.root)
        for value, expected in [([' requirements ', '', 'scope', 'scope'], ['requirements', 'scope']),
                                (' schedule ', ['schedule']), (None, [])]:
            with self.subTest(value=value):
                row = jobs.update(self.root, 'fixture-job', {
                    'base': row, 'actor': 'fixture', 'metadata': {'jd_missing_fields': value},
                })
                self.assertEqual(row['missing_fields'], expected)
                self.assertEqual(jobs.open_job(self.root, 'fixture-job')['missing_fields'], expected)
                self.assertEqual(jobs.overview(self.root, 'fixture-job')['job']['missing_fields'], expected)
                self.assertEqual(jobs.list_jobs(self.root, summary=True)[0]['missing_fields'], expected)
                index_db.rebuild(self.root, full=True)
                self.assertEqual(jobs.list_jobs(self.root, summary=True)[0]['missing_fields'], expected)

    def test_overview_finds_screening_case_with_json_escaped_job_id(self):
        job_id = '合成岗位'
        self.job(job_id)
        case = screening.create(self.root, 'fixture-case', [job_id])
        path = self.write_json(self.root / '筛选/fixture-case/记录.json', case, ascii_only=True)
        self.assertIn('\\u', path.read_text(encoding='utf-8'))
        self.assertEqual([item['case_id'] for item in jobs.overview(self.root, job_id)['screening']],
                         ['fixture-case'])

    def test_overview_recommends_screening_for_new_job(self):
        self.job('fixture-job')
        actions = jobs.overview(self.root, 'fixture-job')['next_actions']
        self.assertTrue(any('筛选案' in action for action in actions))
        self.assertTrue(all('record create' not in action for action in actions))

    def test_matching_rejects_malformed_judgments_before_saving(self):
        self.job('fixture-job')
        screening.create(self.root, 'fixture-case', ['fixture-job'])
        case_path = self.root / '筛选/fixture-case/记录.json'
        before = case_path.read_bytes()
        for judgment in ('A', ['A'], {}, {'tier': []}, {'tier': ' '}):
            with self.subTest(judgment=judgment):
                with self.assertRaisesRegex(ValueError, 'judgment'):
                    screening.record(self.root, 'fixture-case', {
                        'stage': 'matching', 'actor': 'fixture', 'items': [
                            {'job_id': 'fixture-job', 'judgment': judgment},
                        ],
                    })
                self.assertEqual(case_path.read_bytes(), before)
        item, = screening.record(self.root, 'fixture-case', {
            'stage': 'matching', 'actor': 'fixture', 'items': [
                {'job_id': 'fixture-job', 'judgment': {'tier': 'A'}},
            ],
        })
        self.assertEqual(item['judgment'], {'tier': 'A'})

    def test_screen_status_preserves_historical_string_judgment(self):
        self.job('fixture-job')
        case = screening.create(self.root, 'fixture-case', ['fixture-job'])
        case['events'] = [
            {'id': 'fixture-event', 'job_id': 'fixture-job', 'stage': 'matching',
             'basis': 'historical', 'judgment': 'historical text'},
            {'id': 'tier-event', 'job_id': 'fixture-job', 'stage': 'deep',
             'basis': 'historical', 'judgment': {'tier': 1}},
            {'id': 'invalid-tier-event', 'job_id': 'fixture-job', 'stage': 'research',
             'basis': 'historical', 'judgment': {'tier': ['A']}},
        ]
        self.write_json(self.root / '筛选/fixture-case/记录.json', case)
        result = screening.status(self.root, 'fixture-case')
        self.assertEqual(result['events'][0]['judgment'], 'historical text')
        self.assertEqual(result['historical_labels'], {1: 1})

    def test_object_and_nested_legacy_locations_index_as_searchable_text(self):
        self.write_json(self.root / '岗位/object-job/岗位.json', {
            'id': 'object-job', 'jd': None,
            'locations': {'remote': ['Moonbase', {'zone': 'Orbit'}], 'office': 'Station'},
        })
        self.write_json(self.root / '岗位/list-job/岗位.json', {
            'id': 'list-job', 'jd': None, 'legacy': {'locations': ['Outpost', {'zone': 'Annex'}, 42]},
        })
        index_db.rebuild(self.root, full=True)
        for query, job_id in [('Orbit', 'object-job'), ('Annex', 'list-job'), ('42', 'list-job')]:
            self.assertEqual([r['id'] for r in index_db.query_jobs(self.root, q=query)], [job_id])
        self.assertEqual(jobs.overview(self.root, 'object-job')['job']['locations'],
                         ['Station', 'Moonbase', 'Orbit'])

    def test_job_import_rejects_invalid_locations_with_clear_error(self):
        for locations in ({'office': 'Station'}, ['Outpost', {'zone': 'Annex'}], 42):
            with self.subTest(locations=locations):
                with self.assertRaisesRegex(ValueError, 'locations'):
                    self.job('fixture-job', locations=locations)
                self.assertFalse((self.root / '岗位').exists())

    def test_legacy_aliases_and_standard_field_priority_match_in_index_and_overview(self):
        fixtures = [
            ('canonical', {'company': 'Canonical employer', 'title': 'Canonical role', 'locations': ['Outpost'],
                           'job_title': 'Alternate role',
                           'legacy': {'company': 'Older employer', 'job_title': 'Older role', 'locations': 'Station'}},
             ('Canonical employer', 'Canonical role', ['Outpost'])),
            ('legacy-company', {'job_title': 'Top-level role', 'legacy': {
                'company': 'Older employer', 'recruitment_entity': 'Alternate employer',
                'job_title': 'Older role', 'locations': ['Outpost'], 'city': 'Station',
            }}, ('Older employer', 'Top-level role', ['Outpost'])),
            ('recruitment-entity', {'legacy': {
                'recruitment_entity': 'Fixture entity', 'employer': 'Alternate employer',
                'job_title': 'Fixture role', 'title': 'Alternate role', 'city': 'Station', 'location': 'Annex',
            }}, ('Fixture entity', 'Fixture role', 'Station')),
            ('employer', {'legacy': {'employer': 'Fixture employer', 'position': 'Fixture position',
                                    'location': 'Annex', '工作地点': 'Station'}},
             ('Fixture employer', 'Fixture position', 'Annex')),
            ('legacy-job', {'legacy': {'公司': '合成公司', 'job': '合成职位', '岗位名称': '备用职位', '工作地点': '合成地点'}},
             ('合成公司', '合成职位', '合成地点')),
            ('legacy-cjk', {'legacy': {'公司': '合成公司', '岗位名称': '合成岗位', '工作地点': ['合成地点']}},
             ('合成公司', '合成岗位', ['合成地点'])),
            ('legacy-title', {'legacy': {'title': 'Fixture title', 'position': 'Alternate role'}},
             (None, 'Fixture title', None)),
        ]
        for job_id, metadata, _ in fixtures:
            self.write_json(self.root / f'岗位/{job_id}/岗位.json', {'id': job_id, 'jd': None, **metadata})
        index_db.rebuild(self.root, full=True)
        self.sql("UPDATE jobs SET company=NULL, title=NULL, locations=NULL")
        self.sql("UPDATE meta SET value='1' WHERE key='schema_version'")
        self.assertTrue(index_db.index_status(self.root)['stale'])
        indexed = {row['id']: row for row in jobs.list_jobs(self.root, summary=True)}
        self.assertEqual(index_db.index_status(self.root)['meta']['schema_version'], '2')
        for job_id, _, expected in fixtures:
            with self.subTest(job_id=job_id):
                for row in (indexed[job_id], jobs.overview(self.root, job_id)['job']):
                    self.assertEqual((row['company'], row['title'], row['locations']), expected)

    def test_incremental_rebuild_refreshes_summaries_cached_by_older_versions(self):
        self.job('fixture-job', recruitment_entity='Fixture employer')
        index_db.rebuild(self.root)
        self.sql("UPDATE jobs SET company=NULL WHERE id='fixture-job'")
        self.sql("DELETE FROM meta WHERE key='job-summary-version'")
        index_db.rebuild(self.root)
        row, = index_db.query_jobs(self.root, company='fixture employer')
        self.assertEqual(row['id'], 'fixture-job')
