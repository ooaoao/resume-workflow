"""Contract D export and renderer regression coverage."""
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from resume_workflow import materials, webcopy


REPO = Path(__file__).resolve().parents[1]
PAYLOAD_KEYS = {
    'schema_version', 'generated_at', 'source_material', 'source_revision',
    'webcopy_path', 'entries', 'todos', 'format_issues',
}
SNIPPET_CASES = (
    (200, '200字以内短版', (True, True, True)),
    (201, '200字以内短版（超限）', (False, True, True)),
    (300, '300字以内短版', (False, True, True)),
    (301, '标准详版', (False, False, True)),
    (500, '500字以内详版', (False, False, True)),
    (501, '500字以内详版（超限）', (False, False, False)),
)
BACKGROUND = '# 测试背景\n\n## 三、实习经历\n\n### 3.1 示例经历\n\n归档事实。\n'
WEBCOPY = (
    '# 网申直填库\n\n## 三、实习经历\n\n### 3.1 示例经历\n\n'
    '| 网申字段 | 内容 |\n| --- | --- |\n| 公司名称 | 示例单位 |\n\n'
    + '\n'.join(f'- **{label}**：{"文" * count}' for count, label, _ in SNIPPET_CASES)
    + '\n\n#### 问题 1：实习收获？\n'
    '- **参考回答**：以核实的事实作答。\n\n'
    '### 3.2 补充资料\n\n'
    '| 网申字段 | 内容 |\n| --- | --- |\n| 联系方式 | 【待补充】 |### 3.3 粘连标题\n'
)


class ExportPayloadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'data'
        self.source = materials.initialize(self.root, '背景', BACKGROUND)
        self.webcopy_path = self.root / webcopy.DEFAULT_WEBCOPY_REL
        self.webcopy_path.parent.mkdir()
        self.webcopy_path.write_text(WEBCOPY, encoding='utf-8-sig')

    def test_exact_contract_and_character_limits(self):
        payload = webcopy.export_payload(self.root)
        self.assertEqual(set(payload), PAYLOAD_KEYS)
        self.assertEqual(payload['schema_version'], 1)
        self.assertEqual(datetime.fromisoformat(payload['generated_at']).utcoffset(), timedelta(0))
        self.assertEqual(payload['source_material'], '背景')
        self.assertEqual(payload['source_revision'], self.source['revision'])
        self.assertEqual(payload['webcopy_path'], webcopy.DEFAULT_WEBCOPY_REL)
        self.assertEqual([entry['id'] for entry in payload['entries']], ['3.1', '3.2'])

        entry = payload['entries'][0]
        self.assertEqual(set(entry), {'id', 'chapter', 'title', 'fields', 'snippets'})
        self.assertEqual(entry['chapter'], '三、实习经历')
        self.assertEqual(entry['title'], '示例经历')
        self.assertEqual(entry['fields'], [{'field': '公司名称', 'value': '示例单位', 'extra': []}])
        self.assertEqual(len(entry['snippets']), len(SNIPPET_CASES) + 1)
        for index, (count, label, fits) in enumerate(SNIPPET_CASES):
            with self.subTest(count=count):
                limit = int(label[:3]) if '字以内' in label else None
                self.assertEqual(entry['snippets'][index], {
                    'label': label,
                    'question': None,
                    'char_count': count,
                    'claimed_limit': limit,
                    'exceeds_limit': limit is not None and count > limit,
                    'fits': dict(zip(('200', '300', '500'), fits)),
                    'text': '文' * count,
                })
        self.assertEqual(entry['snippets'][-1]['question'], '问题 1：实习收获？')
        self.assertEqual([todo['placeholder'] for todo in payload['todos']], ['【待补充】'])
        self.assertEqual([issue['code'] for issue in payload['format_issues']], ['heading_glued_to_table'])

    def test_output_file_matches_contract(self):
        output = self.root / 'exports' / 'payload.json'
        returned = webcopy.export_payload(self.root, output=output)
        saved = json.loads(output.read_text(encoding='utf-8'))
        self.assertEqual(set(saved), PAYLOAD_KEYS)
        self.assertEqual(returned, {**saved, 'output': str(output.resolve())})
        self.assertIn('实习经历', output.read_text(encoding='utf-8'))

    def test_output_cannot_write_to_materials_webcopy_or_history(self):
        for relative_path, message in (
            ('主资料', 'primary materials'),
            ('主资料/背景.md', 'primary materials'),
            ('主资料/新文件.json', 'primary materials'),
            (webcopy.DEFAULT_WEBCOPY_REL, 'Webcopy'),
            ('网申资料/新文件.json', 'Webcopy'),
            ('历史/主资料/背景/current.json', 'material history'),
        ):
            with self.subTest(path=relative_path), self.assertRaisesRegex(ValueError, message):
                webcopy.export_payload(self.root, output=self.root / relative_path)

    def test_unaccepted_edits_do_not_change_the_material_or_history(self):
        background_path = self.root / '主资料' / '背景.md'
        background_path.write_text(BACKGROUND + '\n未接收的编辑。\n', encoding='utf-8')

        def snapshot():
            return {
                path.relative_to(self.root): path.read_bytes()
                for path in self.root.rglob('*') if path.is_file()
            }

        self.assertTrue(materials.peek_material(self.root, '背景')['dirty'])
        before = snapshot()
        payload = webcopy.export_payload(self.root)
        self.assertEqual(set(payload), PAYLOAD_KEYS | {'source_dirty', 'source_base_revision'})
        self.assertIsNone(payload['source_revision'])
        self.assertTrue(payload['source_dirty'])
        self.assertEqual(payload['source_base_revision'], self.source['revision'])
        self.assertEqual(snapshot(), before)
        self.assertTrue(materials.peek_material(self.root, '背景')['dirty'])
        output = self.root / 'exports' / 'dirty.json'
        webcopy.export_payload(self.root, output=output)
        saved = json.loads(output.read_text(encoding='utf-8'))
        self.assertEqual({key: saved[key] for key in saved if key.startswith('source_')},
                         {key: payload[key] for key in payload if key.startswith('source_')})

    def test_custom_webcopy_with_missing_source(self):
        custom = self.root / 'custom.md'
        custom.write_text(WEBCOPY, encoding='utf-8')
        payload = webcopy.export_payload(self.root, webcopy_file='custom.md', source_material='兴趣')
        self.assertEqual(payload['webcopy_path'], 'custom.md')
        self.assertEqual(payload['source_material'], '兴趣')
        self.assertIsNone(payload['source_revision'])
        (self.root / '主资料/兴趣.md').write_text(BACKGROUND, encoding='utf-8')
        unaccepted = webcopy.export_payload(self.root, webcopy_file=custom, source_material='兴趣')
        self.assertIsNone(unaccepted['source_revision'])
        self.assertTrue(unaccepted['source_dirty'])
        self.assertIsNone(unaccepted['source_base_revision'])
        with self.assertRaisesRegex(ValueError, 'Webcopy'):
            webcopy.export_payload(self.root, webcopy_file=custom, output=custom)
        with self.assertRaisesRegex(FileNotFoundError, 'webcopy file not found'):
            webcopy.export_payload(self.root, webcopy_file='missing.md')


class RendererTest(unittest.TestCase):
    def run_node(self, *args):
        process = subprocess.run(
            ['node', *args], cwd=REPO, capture_output=True, encoding='utf-8', timeout=5,
        )
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        return process.stdout

    def test_renderer_syntax_and_page_box(self):
        self.run_node('--check', 'resume_workflow/renderer/render_stage.mjs')
        self.run_node('--input-type=module', '-e', """
            import assert from 'node:assert/strict';
            import * as stage from './resume_workflow/renderer/render_stage.mjs';
            assert.equal('parseStageArguments' in stage, false);
            assert.equal('stagePlan' in stage, false);
            assert.deepEqual(stage.pagePixels({width: '8in', height: '10in'}), {
              width: 768, height: 960,
            });
            assert.deepEqual(stage.pageBox('@page { size: A4; margin: 10mm 20px; }'), {
              px: {width: 794, height: 1123},
              marginPx: {top: 38, right: 20, bottom: 38, left: 20},
              sizeSource: '@page size A4 (nominal 210mm\\u00d7297mm)',
            });
        """)

    def test_platforms_link_to_public_guide(self):
        config = REPO / 'resume_workflow/config/platforms.json'
        for platform in json.loads(config.read_text(encoding='utf-8')).values():
            self.assertIsNone(platform['adapter_entry'])
            self.assertTrue((REPO / platform['guide_doc']).is_file())


if __name__ == '__main__':
    unittest.main()
