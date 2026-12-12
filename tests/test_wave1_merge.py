import re
import shutil
import tempfile
import unittest
from pathlib import Path

from resume_workflow import assets, delivery, jobs, merge, records, render, storage, tasks, webcopy, workspace_layout


BACKGROUND = '主资料/背景.md'
WEBCOPY = '网申资料/背景素材库_网申直填专用版.md'
SYNC = '网申资料/.webcopy-sync.json'
PROFILE = '配置/profile.json'
APP_REPORT = '网申材料/application/moka/report.json'
DERIVED = ('索引/workspace.db', '索引/workspace.db-wal',
           '索引/workspace.db-shm', '索引/workspace.db-journal')


def write(root, relative, data):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def snapshot(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob('*') if path.is_file() and path.name != '.save.lock'}


class Wave1MergeTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = directory / 'source'
        self.target = directory / 'target'
        self.source.mkdir()
        self.spec = {'source_root': str(self.source), 'source_kind': 'synthetic',
                     'target_kind': 'synthetic'}

    def create_application(self, report=APP_REPORT, *, reports=None):
        data = {'state': 'draft_saved', 'report_path': report}
        if reports is not None:
            data['reports'] = reports
        write(self.source, '业务记录/application/当前.json', storage.json_bytes({
            'id': 'application', 'revision': 'rev-1', 'recorded_at': '2026-11-18T00:00:00+00:00',
            'evidence': [],
            'kind': 'application', 'actor': 'test-actor', 'data': data,
        }))

    def test_domain_walk_skips_derived_files_and_missing_directories(self):
        ordinary = ('索引/a.json', '索引/nested/workspace.db', '索引/z.json')
        for relative in (*reversed(ordinary), *DERIVED, BACKGROUND):
            write(self.source, relative, b'fixture')
        domains = ('任务', '索引')

        self.assertEqual(workspace_layout.iter_domain_files(self.source, domains), list(ordinary))
        self.assertEqual(workspace_layout.iter_domain_files(self.source, domains, exclude_derived=False),
                         sorted((*ordinary, *DERIVED)))
        self.assertTrue(workspace_layout.is_derived_index_path('./索引//workspace.db-journal'))
        self.assertFalse(workspace_layout.is_derived_index_path('索引/nested/workspace.db'))

    def test_merged_workspace_is_usable_after_source_deletion(self):
        write(self.source, BACKGROUND, '# 测试\n\n### 3.1 示例实习\n\n- 整理产品台账。\n'.encode())
        write(self.source, WEBCOPY, '# 网申直填\n\n### 3.1 示例实习\n\n- 整理产品台账。\n'.encode())
        webcopy.sync_baseline(self.source)
        write(self.source, PROFILE, b'{"name": "Test Candidate"}\n')
        for relative in DERIVED:
            write(self.source, relative, b'dummy sqlite file')
        write(self.source, '索引/保留.json', b'{}\n')

        raw_font = write(self.source.parent, 'fixture.ttf', b'synthetic font bytes')
        pool_path, pool_bytes = assets.stage_asset(self.source, raw_font)
        jd = write(self.source.parent, 'jd.md', '# 示例岗位\n- 维护台账。\n'.encode())
        jobs.import_job(self.source, 'target-job', jd, {'jd_status': '全文'})
        tasks.create_task(self.source, 'resume', 'target-job', 'author')
        work = tasks.save_revision(self.source, 'resume', {
            'materials': ['背景'], 'content': {'resources': {'font_w04': str(raw_font)}},
            'config': {},
        }, 'author')
        revision = work['revision']
        for name, data in {'resume.html': b'<p>Test</p>', 'html_dom.json': b'{"printPagination":{"pages":1,"pageSizesPt":[[0,0,595.28,841.89]]}}',
                           'html_preview.png': b'preview', 'html_check.json': b'{"failures": []}'}.items():
            write(self.source, f"{work['path']}/{name}", data)
        review_bytes = b'Independent review fixture\n'
        report = write(self.source.parent, 'review.md', review_bytes)
        review = delivery.record_review(self.source, 'resume', revision, {
            'kind': 'content-page', 'reviewer': 'reviewer', 'status': 'accepted', 'findings': [],
            'binding': render.binding(self.source, 'resume', revision), 'report_file': str(report),
        })
        write(self.source, APP_REPORT, b'{"status": "draft_saved"}\n')
        self.create_application()
        preserved = {relative: (self.source / relative).read_bytes()
                     for relative in (BACKGROUND, APP_REPORT, WEBCOPY, SYNC, PROFILE, '索引/保留.json')}

        result = merge.import_saved(self.target, 'import', self.spec)
        self.assertGreater(result['copied'], 0)
        shutil.rmtree(self.source)

        for relative in DERIVED:
            self.assertFalse((self.target / relative).exists(), relative)
        for relative, data in preserved.items():
            self.assertEqual((self.target / relative).read_bytes(), data, relative)
        exported = tasks.export_spec(self.target, 'resume', revision)
        self.assertEqual(exported['content']['resources']['font_w04'], pool_path)
        self.assertEqual((self.target / pool_path).read_bytes(), pool_bytes)
        binding = render.binding(self.target, 'resume', revision)
        self.assertEqual(delivery.require_review(self.target, 'resume', revision, 'content-page', binding), review)
        self.assertEqual((self.target / work['path'] / review['report']).read_bytes(), review_bytes)
        row = records.show(self.target, 'application')
        self.assertTrue(records.interpret_application(row, root=self.target)['retention']['report_files_ok'])
        self.assertTrue(webcopy.status(self.target)['sync']['initialized'])

    def test_missing_dependencies_are_reported_before_any_business_write(self):
        missing_asset = '资产池/deadbeef.ttf'
        work = '任务/resume/版本/r1'
        legacy_work = '任务/older/r2'
        write(self.source, BACKGROUND, b'Incoming background')
        write(self.source, work + '/content.json', storage.json_bytes({'resources': {'font_w04': missing_asset}}))
        write(self.source, legacy_work + '/content.json', storage.json_bytes({'resources': {'photo': '资源/photo.png'}}))
        review_report = '审查/content-page-missing.md'
        write(self.source, work + '/审查/content-page.json', storage.json_bytes({'report': review_report}))
        orphan = '任务/resume/版本/r2'
        write(self.source, orphan + '/作品.json', storage.json_bytes({'kind': 'structured'}))
        self.create_application(reports=['网申材料/application/extra.json'])
        write(self.target, missing_asset, b'target-only asset')
        before = snapshot(self.target)

        with self.assertRaises(ValueError) as error:
            merge.import_saved(self.target, 'import', self.spec)

        for relative in (missing_asset, legacy_work + '/资源/photo.png', work + '/' + review_report,
                         orphan + '/content.json', APP_REPORT, '网申材料/application/extra.json'):
            self.assertIn(relative, str(error.exception))
        self.assertEqual(snapshot(self.target), before)

    def test_dependency_outside_transfer_domains_requires_identical_target_copy(self):
        report = 'existing/report.json'
        data = b'{"status": "draft_saved"}\n'
        write(self.source, report, data)
        self.create_application(report)
        with self.assertRaisesRegex(ValueError, re.escape(report)):
            merge.import_saved(self.target, 'import', self.spec)
        self.assertEqual(snapshot(self.target), {})

        write(self.target, report, b'different bytes')
        before = snapshot(self.target)
        outcome = merge.import_saved(self.target, 'import', self.spec)
        self.assertEqual(outcome['status'], 'conflict')
        self.assertEqual(outcome['conflicts'], [report])
        self.assertEqual(snapshot(self.target), before)

        write(self.target, report, data)
        merge.import_saved(self.target, 'import', self.spec)
        self.assertTrue(records.show(self.target, 'application')['interpreted']['retention']['report_files_ok'])

    def test_either_webcopy_conflict_reports_the_pair_before_copying(self):
        write(self.source, WEBCOPY, b'incoming copy')
        write(self.source, SYNC, b'{"note": "incoming"}')
        write(self.source, BACKGROUND, b'Incoming background')
        for conflicting in (WEBCOPY, SYNC):
            with self.subTest(conflicting=conflicting):
                target = self.target / Path(conflicting).suffix.lstrip('.')
                write(target, conflicting, b'locally edited')
                before = snapshot(target)

                outcome = merge.import_saved(target, 'import', self.spec)

                self.assertEqual(outcome['status'], 'conflict')
                self.assertCountEqual(outcome['conflicts'], [WEBCOPY, SYNC])
                self.assertEqual(snapshot(target), before)

    def test_differing_profile_blocks_merge_before_copying(self):
        write(self.source, PROFILE, b'{"name": "incoming"}')
        write(self.source, BACKGROUND, b'Incoming background')
        write(self.target, PROFILE, b'{"name": "local"}')
        before = snapshot(self.target)

        outcome = merge.import_saved(self.target, 'import', self.spec)

        self.assertEqual(outcome['status'], 'conflict')
        self.assertEqual(outcome['conflicts'], [PROFILE])
        self.assertEqual(snapshot(self.target), before)

    def test_material_choices_still_select_and_archive_current_files(self):
        incoming = b'Incoming background'
        existing = b'Existing background'
        write(self.source, BACKGROUND, incoming)
        write(self.target, BACKGROUND, existing)
        with self.assertRaisesRegex(ValueError, 'materials must map'):
            merge.import_saved(self.target, 'import', {**self.spec, 'materials': {'profile': 'incoming'}})
        outcome = merge.import_saved(self.target, 'import', self.spec)
        self.assertEqual(outcome['conflicts'], [BACKGROUND])
        self.assertEqual(snapshot(self.target), {BACKGROUND: existing})

        for choice, expected in (('keep', existing), ('incoming', incoming)):
            with self.subTest(choice=choice):
                target = self.target / choice
                write(target, BACKGROUND, existing)
                merge.import_saved(target, 'import', {**self.spec, 'materials': {'背景': choice}})
                self.assertEqual((target / BACKGROUND).read_bytes(), expected)
                self.assertEqual((target / '历史/归并/import/existing/背景.md').read_bytes(), existing)
                self.assertEqual((target / '历史/归并/import/incoming/背景.md').read_bytes(), incoming)
