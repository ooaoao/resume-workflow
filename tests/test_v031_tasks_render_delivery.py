import json
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from resume_workflow import delivery, index_db, jobs, profile_config, render, storage as s, tasks


REPO = Path(__file__).resolve().parents[1]
AUTHOR = 'fixture-author'
TASK = 'fixture-task'
PHOTO = 'iVBORw0KGgoAAAANSUhEUgAAADwAAABQCAAAAABgoUmPAAAAKklEQVR4nO3LoQ0AAAwCMP6XXLwjUEta33QQWZZlWZZlWZZlWZZlWe6rfNgvshdWAIk0AAAAAElFTkSuQmCC'
THIN_IMAGE = 'iVBORw0KGgoAAAANSUhEUgAAADwAAAABCAAAAACnc5LdAAAADElEQVR4nGOYRAEAABQlIjnigGCLAAAAAElFTkSuQmCC'
PIXEL = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGOYBAAAlACTYzCk8wAAAABJRU5ErkJggg=='


class TaskRenderDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.temp / 'data'
        self.root.mkdir()
        jd = self.temp / 'job.md'
        jd.write_text('Synthetic job description.', encoding='utf-8')
        jobs.import_job(self.root, 'fixture-job', jd, {'jd_status': '全文'})
        self.html = self.temp / 'fixture.html'
        self.write_html()

    def write_html(self, *, page='A4', image=None):
        img = f'<img src="data:image/png;base64,{image}">' if image else ''
        self.html.write_text(
            '<html><head><style>'
            '@font-face{font-family:f1;src:url(data:font/ttf;base64,AAAA)}'
            '@font-face{font-family:f2;src:url(data:font/ttf;base64,BBBB)}'
            f'@page{{size:{page};margin:0}}'
            f'</style></head><body><div>Fixture text</div>{img}</body></html>',
            encoding='utf-8',
        )

    def create_task(self, task_id=TASK):
        return tasks.create_task(self.root, task_id, 'fixture-job', AUTHOR)

    def import_revision(self, purpose='resume'):
        return tasks.import_artifact(self.root, TASK, self.html, AUTHOR, purpose, [])['revision']

    def render_html(self, revision, *, images=(), sizes=((0, 0, 595.28, 841.89),)):
        def backend(folder, stage, chrome):
            self.assertEqual(stage, 'html')
            dom = {
                'overflow': [], 'clipping': [], 'bodyHeight': 100,
                'page': {'printArea': {'height': 800}},
                'images': list(images),
            }
            if sizes is not None:
                dom['printPagination'] = {'pages': len(sizes), 'pageSizesPt': sizes}
            (folder / 'html_dom.json').write_bytes(s.json_bytes(dom))
            (folder / 'html_preview.png').write_bytes(b'fixture preview')

        with (patch.object(render, '_backend', side_effect=backend),
              patch.object(render, 'font_failures', return_value=[]),
              patch('pymupdf.Font', return_value=type('FixtureFont', (), {'name': 'Fixture Font'})())):
            return render.render_html(self.root, TASK, revision)

    def accept_review(self, revision, kind, binding):
        report = self.temp / 'review.md'
        report.write_text('Synthetic review report.', encoding='utf-8')
        return delivery.record_review(self.root, TASK, revision, {
            'kind': kind, 'reviewer': 'fixture-reviewer', 'status': 'accepted',
            'findings': [], 'binding': binding, 'report_file': str(report),
        })

    def test_render_counts_woff2_in_style_only(self):
        self.create_task()
        page = self.html.read_text(encoding='utf8').replace('font/ttf', 'font/woff2')
        page = page.replace('<div>', '<div data-example="data:font/woff2;base64,CCCC">')
        self.html.write_text(page, encoding='utf8')
        self.render_html(self.import_revision())
        self.html.write_text(page.replace('url(data:font/woff2;base64,BBBB)', 'local(f2)'), encoding='utf8')
        revision = self.import_revision()
        with self.assertRaisesRegex(ValueError, 'two embedded fonts'):
            self.render_html(revision)

    def seed_pdf(self, revision):
        folder, _ = tasks.get_revision(self.root, TASK, revision)
        (folder / 'resume.pdf').write_bytes(b'%PDF synthetic fixture')
        (folder / 'pdf_dom.json').write_bytes(s.json_bytes({}))
        (folder / 'pdf_check.json').write_bytes(s.json_bytes({'failures': [], 'pages': 1}))
        (folder / 'pdf_preview.png').write_bytes(b'fixture pdf preview')
        bound = render.binding(self.root, TASK, revision, pdf=True)
        (folder / 'pdf_binding.json').write_bytes(s.json_bytes(bound))
        return bound

    def prepare_delivery(self):
        self.create_task()
        revision = self.import_revision()
        html = self.render_html(revision)
        self.accept_review(revision, 'content-page', html['binding'])
        self.accept_review(revision, 'pdf', self.seed_pdf(revision))
        return revision

    def assert_index_warning(self, result):
        self.assertIn('index rebuild', result['index_sync_warning'])
        self.assertEqual((self.root / '索引/.index-stale').read_bytes(), b'stale\n')

    def test_r2_old_full_jd_with_missing_fields_cannot_be_used_to_draft(self):
        self.create_task()
        job_file = self.root / '岗位/fixture-job/岗位.json'
        job = s.read_json(job_file)
        for location, incomplete in (
            ('current', {**job, 'missing_fields': ['fixture field']}),
            ('legacy', {**job, 'legacy': {**job['legacy'], 'jd_missing_fields': ['fixture field']}}),
        ):
            with self.subTest(location=location):
                s.atomic(job_file, s.json_bytes(incomplete))
                with self.assertRaisesRegex(ValueError, '全文JD'):
                    self.create_task(f'{location}-task')
                with self.assertRaisesRegex(ValueError, '全文JD'):
                    tasks.save_revision(self.root, TASK, {'content': {}, 'config': {}}, AUTHOR)
                with self.assertRaisesRegex(ValueError, 'full JD'):
                    self.import_revision()
                self.assertIsNone(tasks.load(self.root, TASK)['current_revision'])

    def test_a08_task_writes_return_business_ids_when_index_sync_fails(self):
        index_db.ensure_index(self.root)
        failures = (sqlite3.OperationalError('database is locked'), PermissionError('read-only index'),
                    ValueError('invalid index input'))
        for position, failure in enumerate(failures):
            with self.subTest(failure=type(failure).__name__):
                s.unlink(self.root / '索引/.index-stale', missing_ok=True)
                task_id = f'{TASK}-{position}'
                with patch.object(index_db, 'upsert_task', side_effect=failure) as upsert:
                    created = self.create_task(task_id)
                    self.assertEqual(created['id'], task_id)
                    self.assert_index_warning(created)
                    self.assertNotIn('index_sync_warning', tasks.load(self.root, task_id))

                    saved = tasks.save_revision(self.root, task_id, {'content': {}, 'config': {}}, AUTHOR)
                    self.assert_index_warning(saved)
                    self.assertEqual(tasks.load(self.root, task_id)['current_revision'], saved['revision'])
                    self.assertEqual(tasks.get_revision(self.root, task_id, saved['revision'])[1]['kind'], 'structured')

                    imported = tasks.import_artifact(self.root, task_id, self.html, AUTHOR, 'resume', [])
                    self.assert_index_warning(imported)
                    self.assertEqual(tasks.load(self.root, task_id)['current_revision'], imported['revision'])
                    folder, work = tasks.get_revision(self.root, task_id, imported['revision'])
                    self.assertEqual(work['kind'], 'html')
                    self.assertEqual((folder / 'resume.html').read_bytes(), self.html.read_bytes())
                    self.assertEqual(upsert.call_count, 3)

    def test_a27_delivery_updates_index_on_commit_and_idempotent_retry(self):
        revision = self.prepare_delivery()
        index_db.ensure_index(self.root)
        result = delivery.deliver(self.root, TASK, revision)
        reg_rel = result['path'] + '/登记.json'
        pdf_rel = result['path'] + '/resume.pdf'
        self.assertNotIn('index_sync_warning', result)
        with closing(sqlite3.connect(index_db.db_path(self.root))) as conn:
            query = 'SELECT task_id, revision, reg_rel, pdf_rel, state FROM deliveries'
            expected = [(TASK, revision, reg_rel, pdf_rel, 'delivered')]
            self.assertEqual(conn.execute(query).fetchall(), expected)
            with conn:
                conn.execute('DELETE FROM deliveries')
                conn.execute('UPDATE tasks SET delivered_count=0, latest_pdf_rel=NULL WHERE id=?', (TASK,))

            with patch.object(s, 'commit', side_effect=AssertionError('retry rewrote the delivery')):
                self.assertEqual(delivery.deliver(self.root, TASK, revision), result)
            self.assertEqual(conn.execute(query).fetchall(), expected)
            self.assertEqual(conn.execute(
                'SELECT delivered_count, latest_pdf_rel FROM tasks WHERE id=?', (TASK,),
            ).fetchone(), (1, pdf_rel))

    def test_a08_delivery_returns_committed_result_when_index_sync_fails(self):
        revision = self.prepare_delivery()
        index_db.ensure_index(self.root)
        with patch.object(index_db, 'upsert_delivery', side_effect=PermissionError('read-only index')):
            first = delivery.deliver(self.root, TASK, revision)
        registration = self.root / first['path'] / '登记.json'
        persisted = s.read_json(registration)
        self.assertEqual(persisted['state'], 'delivered')
        self.assertEqual(persisted['revision'], revision)
        self.assertTrue(registration.with_name('resume.pdf').is_file())
        self.assert_index_warning(first)
        self.assertNotIn('index_sync_warning', persisted)

        with patch.object(index_db, 'upsert_delivery', side_effect=sqlite3.OperationalError('database is locked')):
            retry = delivery.deliver(self.root, TASK, revision)
        self.assert_index_warning(retry)
        self.assertEqual(s.read_json(registration), persisted)
        s.unlink(self.root / '索引/.index-stale')
        with patch.object(index_db, 'upsert_delivery', side_effect=ValueError('invalid index input')):
            self.assert_index_warning(delivery.deliver(self.root, TASK, revision))
        self.assertEqual(delivery.deliver(self.root, TASK, revision), persisted)

    def test_r2_stale_marker_write_error_does_not_hide_a_committed_task(self):
        index_db.ensure_index(self.root)
        atomic = s.atomic

        def fail_marker(file, data):
            if file.name == '.index-stale':
                raise OSError('cannot write marker')
            return atomic(file, data)

        with (patch.object(s, 'atomic', side_effect=fail_marker),
              patch.object(index_db, 'upsert_task', side_effect=ValueError('invalid index input'))):
            result = self.create_task()
        self.assertIn('invalid index input', result['index_sync_warning'])
        self.assertEqual(tasks.load(self.root, TASK)['id'], TASK)

    def test_a27_delivery_leaves_absent_index_uncreated(self):
        revision = self.prepare_delivery()
        with patch.object(index_db, 'upsert_delivery') as upsert:
            result = delivery.deliver(self.root, TASK, revision)
            self.assertEqual(delivery.deliver(self.root, TASK, revision), result)
        upsert.assert_not_called()
        self.assertFalse(index_db.db_path(self.root).exists())

    def test_a30_imported_html_requires_a_loaded_photo_when_configured(self):
        self.create_task()
        cfg = self.root / profile_config.PROFILE_REL
        cfg.parent.mkdir()
        broken = {'complete': True, 'naturalWidth': 0}
        loaded = {'complete': True, 'naturalWidth': 60}
        for required, image, images, expected_failure in (
            (False, None, [], False), (True, None, [], True), (True, PHOTO, [broken], True),
            (True, PIXEL, [{'complete': True, 'naturalWidth': 1}], True),
            (True, THIN_IMAGE, [loaded], True), (True, PHOTO, [loaded], False),
        ):
            with self.subTest(required=required, images=images):
                cfg.write_text(json.dumps({'render': {'require_photo': required}}), encoding='utf-8')
                self.write_html(image=image)
                revision = self.import_revision()
                rendered = self.render_html(revision, images=images)
                failures = rendered['check']['failures']
                if expected_failure:
                    self.assertTrue(any('fully loaded embedded photo' in failure for failure in failures))
                    with self.assertRaisesRegex(ValueError, 'technical checks failed'):
                        self.accept_review(revision, 'content-page', rendered['binding'])
                else:
                    self.assertEqual(failures, [])
                    self.accept_review(revision, 'content-page', rendered['binding'])

    def test_a30_cached_import_cannot_bypass_new_photo_requirement(self):
        self.create_task()
        revision = self.import_revision()
        rendered = self.render_html(revision)
        self.assertEqual(rendered['check']['failures'], [])
        cached = render.render_html(self.root, TASK, revision)
        self.assertEqual(cached['binding'], rendered['binding'])
        self.assertEqual(cached['check']['failures'], [])
        cfg = self.root / profile_config.PROFILE_REL
        cfg.parent.mkdir()
        cfg.write_text('{"render":{"require_photo":true}}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'fully loaded embedded photo'):
            render.render_html(self.root, TASK, revision)

    def test_a32_html_print_pagination_rejects_letter_and_multiple_pages(self):
        self.create_task()
        a4 = (0, 0, 595, 842)
        for paper, sizes, expected in (
            ('Letter', [(0, 0, 612, 792)], 'HTML print page size is not A4'),
            ('A4', [(5, 4, 601.29, 845.89)], 'HTML print page size is not A4'),
            ('A4', [a4, a4], 'HTML print pagination must have one A4 page'),
            ('595pt 842pt', [a4], None),
        ):
            with self.subTest(paper=paper, sizes=sizes):
                self.write_html(page=paper)
                revision = self.import_revision()
                result = self.render_html(revision, sizes=sizes)
                if expected:
                    self.assertIn(expected, result['check']['failures'])
                    with self.assertRaisesRegex(ValueError, 'technical checks failed'):
                        self.accept_review(revision, 'content-page', result['binding'])
                else:
                    self.assertEqual(result['check']['failures'], [])

    def test_a32_cached_letter_check_requires_a_new_revision(self):
        self.create_task()
        self.write_html(page='Letter')
        revision = self.import_revision()
        legacy_check = {'failures': [], 'font_names': {400: 'Fixture Font', 500: 'Fixture Font'}}
        with patch.object(render, '_check_dom', return_value=legacy_check):
            result = self.render_html(revision, sizes=[(0, 0, 612, 792)])
        self.assertEqual(result['check']['failures'], [])
        with self.assertRaisesRegex(ValueError, 'HTML print page size is not A4'):
            render.render_html(self.root, TASK, revision)

    def test_r2_reviews_and_delivery_reject_legacy_pass_with_bad_html_evidence(self):
        self.create_task()
        cfg = self.root / profile_config.PROFILE_REL
        for sizes, require_photo, message in (
            ([(0, 0, 612, 792)], False, 'HTML print page size is not A4'),
            (None, False, 'must have one A4 page'),
            ([(0, 0, 595, 842)], True, 'fully loaded embedded photo'),
        ):
            with self.subTest(sizes=sizes, require_photo=require_photo):
                revision = self.import_revision()
                with patch.object(render, '_check_dom', return_value={'failures': []}):
                    html = self.render_html(revision, sizes=sizes)
                pdf = self.seed_pdf(revision)
                folder, _ = tasks.get_revision(self.root, TASK, revision)
                report = '审查/legacy.md'
                report_data = b'Synthetic legacy acceptance.'
                s.atomic(folder / report, report_data)

                def save_legacy_review(kind, binding):
                    s.atomic(folder / f'审查/{kind}.json', s.json_bytes({
                        'status': 'accepted', 'binding': binding, 'report': report,
                        'report_digest': render.digest(report_data),
                    }))

                s.atomic(cfg, s.json_bytes({'render': {'require_photo': require_photo}}))
                with self.assertRaisesRegex(ValueError, message):
                    self.accept_review(revision, 'content-page', html['binding'])
                save_legacy_review('content-page', html['binding'])
                with self.assertRaisesRegex(ValueError, message):
                    self.accept_review(revision, 'pdf', pdf)
                save_legacy_review('pdf', pdf)
                with self.assertRaisesRegex(ValueError, message):
                    delivery.deliver(self.root, TASK, revision)
                self.assertFalse((self.root / '交付' / TASK / revision).exists())

    def test_a33_formal_pdf_rejects_selected_intermediate_revision_even_with_cache(self):
        self.create_task()
        intermediate = self.import_revision('intermediate')
        rendered = self.render_html(intermediate)
        self.accept_review(intermediate, 'content-page', rendered['binding'])
        self.import_revision('resume')
        with self.assertRaisesRegex(ValueError, 'intermediate artifact'):
            render.render_pdf(self.root, TASK, intermediate, formal=True)
        pdf = self.seed_pdf(intermediate)
        self.assertEqual(render.render_pdf(self.root, TASK, intermediate)['binding'], pdf)
        with self.assertRaisesRegex(ValueError, 'intermediate artifact'):
            render.render_pdf(self.root, TASK, intermediate, formal=True)

    def test_a34_convert_reuses_only_matching_author_html_and_source_snapshots(self):
        for name in ('a.md', 'b.md', 'equivalent.md'):
            (self.root / name).write_bytes(b'initial synthetic source')

        def convert(author, sources):
            return tasks.convert_html(self.root, TASK, self.html, author, sources)['revision']

        stage = {'check': {'failures': []}}
        with (patch.object(render, 'render_html', return_value=stage),
              patch.object(render, 'render_pdf', return_value=stage)):
            initial = convert(AUTHOR, ['a.md', 'b.md'])
            self.assertEqual(convert(AUTHOR, ['b.md', 'a.md']), initial)
            author_changed = convert('other-fixture-author', ['a.md', 'b.md'])
            path_changed = convert('other-fixture-author', ['a.md', 'equivalent.md'])
            (self.root / 'equivalent.md').write_bytes(b'changed synthetic source')
            content_changed = convert('other-fixture-author', ['a.md', 'equivalent.md'])
            self.write_html(page='595pt 842pt')
            html_changed = convert('other-fixture-author', ['a.md', 'equivalent.md'])

        self.assertEqual(len({initial, author_changed, path_changed, content_changed, html_changed}), 5)
        old_folder, old = tasks.get_revision(self.root, TASK, path_changed)
        folder, work = tasks.get_revision(self.root, TASK, content_changed)
        self.assertEqual(work['author'], 'other-fixture-author')
        self.assertEqual({ref['source'] for ref in work['sources']}, {'a.md', 'equivalent.md'})
        self.assertEqual((old_folder / old['sources'][1]['snapshot']).read_bytes(), b'initial synthetic source')
        self.assertEqual((folder / work['sources'][1]['snapshot']).read_bytes(), b'changed synthetic source')
        self.assertEqual(work['previous_revision'], path_changed)


class NodeRendererTest(unittest.TestCase):
    def run_node(self, script, *args):
        result = subprocess.run(
            ['node', '--input-type=module', '-e', script, *args], cwd=REPO,
            capture_output=True, encoding='utf-8', timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a31_page_box_accepts_absolute_units_and_unitless_zero(self):
        self.run_node('''
            import assert from 'node:assert/strict';
            import {pageBox} from './resume_workflow/renderer/render_stage.mjs';
            const box = css => pageBox(`@page { ${css} }`);
            const zero = {top: 0, right: 0, bottom: 0, left: 0};
            for (const [css, width] of [['size:A4; margin:0', 794], ['size:595pt 842pt; margin:0mm', 793],
                                        ['size:21cm 297mm; margin:0px', 794], ['size:794px 1123px; margin:0pt', 794]]) {
              const {px, marginPx} = box(css);
              assert.deepEqual(px, {width, height: 1123}, css);
              assert.deepEqual(marginPx, zero, css);
            }
            const letter = box('size:Letter; margin:1in 72pt 2.54cm 96px');
            assert.deepEqual(letter.px, {width: 816, height: 1056});
            assert.deepEqual(letter.marginPx, {top: 96, right: 96, bottom: 96, left: 96});
            assert.deepEqual(box('size:8.5in 11in; margin:0 1CM .5in').marginPx,
                             {top: 0, right: 38, bottom: 48, left: 38});
            assert.throws(() => box('size:A4; margin:3'), /absolute page margin/);
            assert.throws(() => box('size:0 842pt; margin:0'), /absolute positive page size/);
        ''')

    def test_a09_missing_global_websocket_exits_before_profile_or_spawn(self):
        self.run_node('''
            import assert from 'node:assert/strict';
            import fs from 'node:fs';
            import childProcess from 'node:child_process';
            import {syncBuiltinESMExports} from 'node:module';
            delete globalThis.WebSocket;
            fs.mkdtempSync = () => assert.fail('profile creation attempted');
            childProcess.spawn = () => assert.fail('Chromium start attempted');
            syncBuiltinESMExports();
            process.argv.push('fixture.html', 'fixture-output', 'fixture-chromium', 'html');
            process.argv.splice(1, 0, 'render.mjs');
            await assert.rejects(import('./resume_workflow/renderer/render.mjs'), /Node\\.js 22\\+.*WebSocket/);
        ''')

    def test_a09_cleanup_continues_after_both_connection_close_failures(self):
        with tempfile.TemporaryDirectory() as temp:
            html = Path(temp) / 'fixture.html'
            html.write_text('<style>@page { size:A4; margin:0 }</style>', encoding='utf-8')
            self.run_node('''
                import assert from 'node:assert/strict';
                import fs from 'node:fs';
                import os from 'node:os';
                import childProcess from 'node:child_process';
                import {EventEmitter} from 'node:events';
                import {syncBuiltinESMExports} from 'node:module';
                const [html, out] = process.argv.slice(1);
                os.tmpdir = () => out;
                let profile, killed, socketClosed, browserClosed;
                childProcess.spawn = (_chrome, args) => {
                  profile = args.find(arg => arg.startsWith('--user-data-dir=')).split('=')[1];
                  assert(fs.existsSync(profile));
                  const child = new EventEmitter();
                  Object.assign(child, {pid: 1, stderr: new EventEmitter(), exitCode: null, signalCode: null});
                  child.kill = () => {
                    killed = true;
                    child.signalCode = 'SIGTERM';
                    child.emit('close');
                  };
                  queueMicrotask(() => child.stderr.emit('data', 'DevTools listening on ws://fixture'));
                  return child;
                };
                syncBuiltinESMExports();
                globalThis.WebSocket = class {
                  readyState = 1;
                  addEventListener(kind, callback) {
                    if (kind === 'open') queueMicrotask(callback);
                  }
                  send(message) {
                    if (JSON.parse(message).method === 'Browser.close') browserClosed = true;
                    throw Error('fixture CDP send failure');
                  }
                  close() {
                    socketClosed = true;
                    throw Error('fixture socket close failure');
                  }
                };
                process.argv = ['node', 'render.mjs', html, out, 'fixture-chromium', 'html'];
                await assert.rejects(import('./resume_workflow/renderer/render.mjs'), /fixture CDP send failure/);
                assert(browserClosed && socketClosed && killed);
                assert(!fs.existsSync(profile));
            ''', str(html), temp)
