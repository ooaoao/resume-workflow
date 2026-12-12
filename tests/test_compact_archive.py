import base64
import io
import re
import tempfile
import unittest
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable

from resume_workflow import archive, archive_fonts, assets, cli, delivery, render, storage as s
from tests.test_batch2_delivery_and_recovery import _write_deliverable_revision


def command(root, *args):
    return cli.execute(cli.parser().parse_args(['--data-root', str(root), *args]))


def snapshot(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, render.digest(p.read_bytes()) if p.is_file() else None)
            for p in root.rglob('*')}


def full_font():
    chars = '甲乙丙丁，９A未'
    cmap = {ord(c): f'u{ord(c):04X}' for c in chars}
    names = ['.notdef', *cmap.values()]
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder(names)
    builder.setupCharacterMap(cmap)
    builder.setupGlyf({name: TTGlyphPen(None).glyph() for name in names})
    builder.setupHorizontalMetrics({name: (500, 0) for name in names})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    builder.setupNameTable({'familyName': 'Archive Test', 'styleName': 'Regular'})
    builder.setupOS2()
    builder.setupPost()
    # 加入可丢弃的私有表，生成超过门槛的合法字体，避免依赖机器字体。
    builder.font['TEST'] = newTable('TEST')
    builder.font['TEST'].data = bytes(4 * 1024 * 1024)
    buf = io.BytesIO()
    builder.save(buf)
    return buf.getvalue()


def large_page(font):
    data = 'data:font/ttf;base64,' + base64.b64encode(font).decode()
    page = ('\ufeff<html>\r\n<style>/* @font-face {src:url(fake)} */\r\n'
            '@font-face {font-family:"test"; src: url("' + data + '") format("truetype");}\r\n'
            r'.a:before {content:"\4e19";} .a{width:1.2em;}' + '</style>'
            '<div title="乙">甲&#x4e01;</div></html>')
    return page.encode('utf-8')


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'data'
        self.root.mkdir()
        self.task, self.rev = 'archive-case', 'r1'
        self.folder = self.root / '任务' / self.task / '版本' / self.rev
        self.folder.mkdir(parents=True)

    def bind_html(self, folder=None, root=None):
        folder = folder or self.folder
        for name in ('html_preview.png', 'html_dom.json', 'html_check.json'):
            (folder / name).write_bytes(b'{}')
        (folder / '作品.json').write_bytes(s.json_bytes({'revision': folder.name}))
        binding = render.folder_binding(root or self.root, folder, self.task, folder.name)
        (folder / 'html_binding.json').write_bytes(s.json_bytes(binding))

    def test_dry_run_subset_assets_audit_and_replay(self):
        raw_font = full_font()
        html = large_page(raw_font)
        f = self.folder
        (f / 'resume.html').write_bytes(html)
        (f / '资源').mkdir()
        refs = {'first': '资源/first.ttf', 'second': '资源/second.ttf',
                'p1': '资源/a.jpg', 'p2': '资源/b.jpg'}
        for name in refs.values():
            (f / name).write_bytes(raw_font if name.endswith('.ttf') else b'portrait')
        (f / 'content.json').write_bytes(s.json_bytes({'resources': refs}))
        self.bind_html()
        before = snapshot(self.root)
        with patch.object(s, 'lock', side_effect=AssertionError), patch.object(s, 'commit', side_effect=AssertionError):
            dry = command(self.root, 'compact-archive')
            self.assertEqual(dry, command(self.root, 'compact-archive', '--dry-run'))
        self.assertEqual(before, snapshot(self.root))
        self.assertFalse((self.root / '资产池').exists())
        applied = command(self.root, 'compact-archive', '--apply')
        self.assertEqual(applied['errors'], [])
        self.assertEqual(applied['optimized_files'], 5)
        self.assertEqual(applied['estimated_saved_bytes'], dry['estimated_saved_bytes'])
        after = (f / 'resume.html').read_bytes()
        src = re.search(rb'data:font/woff2;base64,([a-zA-Z0-9+/=]+)', after)
        self.assertIsNotNone(src)
        woff = base64.b64decode(src[1])
        with TTFont(io.BytesIO(woff)) as font:
            self.assertEqual(font.flavor, 'woff2')
            self.assertEqual(set(font.getBestCmap()), set(map(ord, '甲乙丙丁，９A')))
        self.assertEqual(assets.embedded_font_name(raw_font), assets.embedded_font_name(woff))
        original_src = re.search(rb'data:font/ttf;base64,[a-zA-Z0-9+/=]+', html)[0]
        self.assertEqual(after.replace(src[0], original_src).replace(b'format("woff2")', b'format("truetype")'), html)
        self.assertEqual(len(list((self.root / '资产池').iterdir())), 2)
        audit = s.read_json(f / 'compaction_audit.json')['events'][0]['files']
        self.assertEqual(audit['resume.html']['before_sha256'], render.digest(html))
        self.assertEqual(audit['resume.html']['before_bytes'], len(html))
        for key, name in refs.items():
            target = s.read_json(f / 'content.json')['resources'][key]
            self.assertEqual(audit[name]['pool_path'], target)
            self.assertFalse((f / name).exists())
            self.assertEqual((self.root / target).stem, render.digest((self.root / target).read_bytes()))
        self.assertEqual(command(self.root, 'compact-archive', '--apply')['applied_groups'], 0)

    def locked_pair(self):
        task = 'locked'
        folder, rev = _write_deliverable_revision(self.root, task, 'job')
        package = self.root / delivery.deliver(self.root, task, rev)['path']
        return task, rev, folder, package

    def test_missing_required_declarations_skip_both_copies(self):
        _, _, folder, package = self.locked_pair()
        for parent, name in ((folder, 'html_binding.json'), (folder, 'pdf_binding.json'),
                             (package, 'html_binding.json'), (package, 'pdf_binding.json'),
                             (package, '登记.json')):
            with self.subTest(parent=parent, name=name):
                path = parent / name
                original = path.read_bytes()
                path.unlink()
                before = snapshot(self.root)
                with patch.object(s, 'commit', side_effect=AssertionError):
                    result = command(self.root, 'compact-archive', '--apply')
                self.assertIn(name, result['errors'][0]['error'])
                self.assertEqual(len(result['skipped'][0]['paths']), 2)
                self.assertEqual(before, snapshot(self.root))
                path.write_bytes(original)

    def test_review_alone_locks_revision(self):
        (self.folder / '审查').mkdir()
        result = command(self.root, 'compact-archive', '--apply')
        self.assertIn('html_binding.json', result['errors'][0]['error'])

    def test_only_bound_resources_move_and_uncertain_html_urls_keep_local_copy(self):
        f = self.folder
        (f / '资源').mkdir()
        refs = {name: '资源/' + name + '.png' for name in ('plain', 'escaped', 'encoded')}
        refs['outside'] = 'outside.png'
        for name in refs.values():
            (f / name).write_bytes(b'photo')
        page = (r'<style>.a{background:url("资源/\65 scaped.png")}</style>'
                '<img src="资源/%65ncoded.png"><img src="资源/plain.png">')
        (f / 'resume.html').write_text(page, encoding='utf8')
        (f / 'content.json').write_bytes(s.json_bytes({'resources': refs}))
        unsigned = command(self.root, 'compact-archive', '--apply')
        self.assertEqual(unsigned['resource_files'], 0)
        self.bind_html()
        result = command(self.root, 'compact-archive', '--apply')
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['resource_files'], 1)
        self.assertEqual((f / 'resume.html').read_text(encoding='utf8'),
                         page.replace('资源/plain.png', 'data:image/png;base64,cGhvdG8='))
        updated = s.read_json(f / 'content.json')['resources']
        for name in ('outside', 'escaped', 'encoded'):
            self.assertEqual(updated[name], refs[name])
            self.assertEqual((f / refs[name]).read_bytes(), b'photo')
        self.assertFalse((f / refs['plain']).exists())
        self.assertEqual((self.root / updated['plain']).read_bytes(), b'photo')

    def test_unresolved_local_url_preserves_candidates(self):
        page = b'<style>.a{background:url(var(--photo))}</style><img src="a.png">'
        self.assertEqual(archive_fonts.rewrite_local_urls(page, {'a.png': b'a'}), (page, {'a.png'}))

    def test_each_revision_stages_shared_pool_bytes(self):
        pool = assets.pool_key(b'shared', '.png')
        for folder in (self.folder, self.folder.with_name('r2')):
            (folder / '资源').mkdir(parents=True)
            (folder / '资源/photo.png').write_bytes(b'shared')
            (folder / 'resume.html').write_bytes(b'page')
            self.bind_html(folder)
        dry = command(self.root, 'compact-archive')
        with patch.object(s, 'commit', wraps=s.commit) as commit:
            result = command(self.root, 'compact-archive', '--apply')
        self.assertEqual(result['applied_groups'], 2, result)
        self.assertEqual(result['estimated_saved_bytes'], dry['estimated_saved_bytes'])
        self.assertEqual([call.args[1][pool] for call in commit.call_args_list], [b'shared'] * 2)
        self.assertEqual([call.kwargs['expected'][pool] for call in commit.call_args_list], [None, b'shared'])

    def test_unchanged_bound_files_and_review_reports_guard_commit_window(self):
        _, _, folder, package = self.locked_pair()
        commit = s.commit
        def external_edit(data, changes, expected):
            for version in (folder, package):
                bound = s.read_json(version / 'pdf_binding.json')['files']
                for name, digest in bound.items():
                    rel = (version / name).relative_to(data).as_posix()
                    self.assertEqual(render.digest(expected[rel]), digest)
                report = s.read_json(version / '审查/pdf.json')['report']
                self.assertIn((version / report).relative_to(data).as_posix(), expected)
            (package / 'pdf_preview.png').write_bytes(b'edited')
            commit(data, changes, expected)
        with (patch.object(archive, 'MIN_HTML_BYTES', 0),
              patch.object(archive_fonts, 'compact_html', return_value=b'new html'),
              patch.object(s, 'commit', side_effect=external_edit)):
            result = command(self.root, 'compact-archive', '--apply')
        self.assertIn('pdf_preview.png', result['errors'][0]['error'])
        self.assertEqual(result['applied_groups'], 0)
        self.assertFalse((folder / 'compaction_audit.json').exists())

    def test_damaged_declarations_leave_entire_pair_intact(self):
        _, _, task, package = self.locked_pair()
        for parent, name in ((task, 'html_binding.json'), (task, 'pdf_binding.json'),
                             (package, '登记.json'), (package, 'pdf_preview.png'),
                             (package, 'html_preview.png'), (task, 'resume.pdf')):
            with self.subTest(name=name):
                path = parent / name
                old = path.read_bytes()
                if name.endswith('.json'):
                    meta = s.read_json(path)
                    meta.get('binding', meta)['files']['resume.html'] = '0' * 64
                    path.write_bytes(s.json_bytes(meta))
                else:
                    path.write_bytes(old + b'changed')
                before = snapshot(self.root)
                with patch.object(s, 'commit', side_effect=AssertionError):
                    result = command(self.root, 'compact-archive', '--apply')
                self.assertEqual(result['status'], 'conflict')
                self.assertEqual(len(result['skipped'][0]['paths']), 2)
                self.assertEqual(result['applied_groups'], 0)
                self.assertEqual(snapshot(self.root), before)
                path.write_bytes(old)

    def test_locked_pair_can_still_be_delivered(self):
        task, rev, folder, package = self.locked_pair()
        html = large_page(full_font())
        for version in (folder, package):
            (version / 'resume.html').write_bytes(html)
            (version / '资源').mkdir()
            (version / '资源/photo.png').write_bytes(b'photo')
            (version / 'content.json').write_bytes(s.json_bytes({'resources': {'photo': '资源/photo.png'}}))
            for stage, kind in (('html', 'content-page'), ('pdf', 'pdf')):
                bound = render.folder_binding(self.root, version, task, rev, pdf=stage == 'pdf')
                (version / f'{stage}_binding.json').write_bytes(s.json_bytes(bound))
                record = version / f'审查/{kind}.json'
                row = s.read_json(record)
                row['binding'] = bound
                record.write_bytes(s.json_bytes(row))
        reg = package / '登记.json'
        row = s.read_json(reg)
        row['binding'] = bound
        reg.write_bytes(s.json_bytes(row))
        evidence = ('resume.pdf', 'pdf_preview.png', 'html_preview.png')
        retained = {name: (folder / name).read_bytes() for name in evidence}
        result = command(self.root, 'compact-archive', '--apply')
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['optimized_files'], 4)
        self.assertEqual(result['applied_groups'], 1)
        self.assertEqual(delivery.deliver(self.root, task, rev), s.read_json(reg))
        for version in (folder, package):
            self.assertEqual(retained, {name: (version / name).read_bytes() for name in evidence})
        self.assertEqual(command(self.root, 'compact-archive')['optimized_files'], 0)

    def test_invalid_font_and_optional_sources(self):
        folder = self.root / '来源保存' / '历史归档'
        folder.mkdir(parents=True)
        raw = large_page(b'broken' * 700000)
        (folder / 'resume.html').write_bytes(raw)
        self.assertEqual(command(self.root, 'compact-archive')['errors'], [])
        result = command(self.root, 'compact-archive', '--include-sources', '--apply')
        self.assertEqual(len(result['errors']), 1)
        self.assertEqual((folder / 'resume.html').read_bytes(), raw)
        (folder / 'resume.html').write_bytes(large_page(full_font()))
        result = command(self.root, 'compact-archive', '--include-sources', '--apply')
        self.assertEqual(result['html_files'], 1, result)

    def test_include_sources_respects_snapshot_manifest(self):
        data = self.root / '来源保存/baseline/data'
        version = data / '任务/demo/版本/v1'
        version.mkdir(parents=True)
        (version / 'resume.html').write_bytes(large_page(full_font()))
        (data / '.snapshot.json').write_bytes(s.json_bytes({'complete': True, 'manifest': []}))
        before = snapshot(data)
        result = command(self.root, 'compact-archive', '--include-sources', '--apply')
        self.assertEqual(result['errors'], [])
        self.assertEqual(result['skipped'][0]['html_files'], 1)
        self.assertEqual(result['estimated_saved_bytes'], 0)
        self.assertEqual(before, snapshot(data))

    def test_source_commits_under_its_own_ready_workspace_lock(self):
        data = self.root / '来源保存/独立/data'
        folder = data / self.folder.relative_to(self.root)
        folder.mkdir(parents=True)
        (folder / 'resume.html').write_bytes(b'old html')
        held = []
        lock, commit = s.lock, s.commit
        @contextmanager
        def observed_lock(path):
            with lock(path):
                held.append(path)
                try:
                    yield
                finally:
                    self.assertEqual(held.pop(), path)

        def checked_commit(path, changes, expected):
            self.assertEqual(path, data)
            self.assertEqual(held, [self.root, data])
            self.assertIn((folder / 'resume.html').relative_to(data).as_posix(), changes)
            commit(path, changes, expected)

        with (patch.object(s, 'lock', observed_lock), patch.object(s, 'commit', checked_commit),
              patch.object(archive, 'MIN_HTML_BYTES', 0),
              patch.object(archive_fonts, 'compact_html', return_value=b'new html')):
            for marker in ('.pending', '.preparing', '.restoring'):
                with self.subTest(marker=marker):
                    state = data / marker
                    state.mkdir()
                    (state / 'interrupted').touch()
                    result = command(self.root, 'compact-archive', '--apply', '--include-sources')
                    self.assertEqual(result['status'], 'conflict')
                    self.assertEqual((folder / 'resume.html').read_bytes(), b'old html')
                    (state / 'interrupted').unlink()
                    state.rmdir()
            applied = command(self.root, 'compact-archive', '--apply', '--include-sources')
            self.assertEqual(applied['applied_groups'], 1, applied)
            self.assertEqual((folder / 'resume.html').read_bytes(), b'new html')

    def test_existing_pool_bytes_survive_interrupted_compaction_and_external_edit(self):
        for damage in (b'corrupt', None):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as tmp:
                data = Path(tmp)
                folder = data / self.folder.relative_to(self.root)
                src = folder / '资源/photo.png'
                src.parent.mkdir(parents=True)
                payload = b'only good photo'
                src.write_bytes(payload)
                (folder / 'resume.html').write_bytes(b'page')
                self.bind_html(folder, data)
                pool_rel = assets.pool_key(payload, '.png')
                pool = data / pool_rel
                pool.parent.mkdir()
                pool.write_bytes(payload)
                replace = s.replace
                def interrupt(src, dst):
                    if dst.parent == data / '.finished':
                        raise OSError('模拟提交末尾掉电')
                    replace(src, dst)
                with patch.object(s, 'replace', interrupt):
                    result = command(data, 'compact-archive', '--apply')
                self.assertIn('模拟提交末尾掉电', result['errors'][0]['error'])
                self.assertFalse(src.exists())
                if damage is None:
                    pool.unlink()
                else:
                    pool.write_bytes(damage)
                with self.assertRaises(s.Conflict):
                    s.resume(data)
                conflict, = s.conflicts(data)
                row, = [r for r in conflict['rows'] if r['path'] == pool_rel]
                journal = data / conflict['path']
                self.assertEqual((journal / f"{row['index']}.after").read_bytes(), payload)

    def test_only_top_level_font_faces_are_subset_with_case_variants(self):
        url = 'url(data:font/ttf;base64,AAAA)'
        rule = '@font-face/**/{src:' + url + '}'
        ignored = ('/* ' + rule + ' */ .a{content:"' + rule + '";--raw:' + rule + '}'
                   '@media print{' + rule + '} .a{--other:src:' + url + '}')
        prefix = '<div data-css="' + rule + '">éΩ</div><style>' + ignored
        page = prefix + rule + '</style>'
        with patch.object(archive_fonts, '_woff2', return_value='converted') as convert:
            after = archive_fonts.compact_html(page.encode())
        convert.assert_called_once()
        self.assertTrue(set('ÉéΩω') <= set(convert.call_args.args[1]))
        self.assertEqual(after.decode(), prefix + '@font-face/**/{src:url(converted)}</style>')

    def test_recovery_after_transactional_delete(self):
        with s.lock(self.root):
            s.commit(self.root, {'old.ttf': b'old'})
            tx = s.prepare(self.root, {'old.ttf': None, 'new.ttf': b'old'})
            original = s.replace

            def interrupt(src, dst):
                if dst == self.root / 'new.ttf':
                    raise OSError('模拟掉电')
                original(src, dst)

            with patch.object(s, 'replace', side_effect=interrupt), self.assertRaises(OSError):
                s.finish(self.root, tx)
        self.assertFalse((self.root / 'old.ttf').exists())
        self.assertEqual(len(s.resume(self.root)['recovered']), 1)
        self.assertEqual((self.root / 'new.ttf').read_bytes(), b'old')
