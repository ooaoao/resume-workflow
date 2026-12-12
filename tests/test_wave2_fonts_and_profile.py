"""WP-2A tests: profile_config Contract A, optional photo, single-pass HTML validation,
font subsetting failure reasons, de-hardcoded webcopy/checklist/legacy rules."""
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from resume_workflow import (
    assets,
    legacy,
    materials,
    presentation,
    profile_config,
    render,
    webcopy,
)


def _sample_content_and_config(font_w04_path, font_w05_path, photo_path=None):
    resources = {
        'font_w04': str(font_w04_path),
        'font_w05': str(font_w05_path),
    }
    if photo_path is not None:
        resources['photo'] = photo_path
    content = {
        'title': '测试简历',
        'name': '测试候选人',
        'alias': 'Candidate',
        'role': '产品运营',
        'contact': '[示例电话]',
        'metrics': [['12 份', '练习表'], ['3 处', '字段差异']],
        'summary': '具备扎实的数据分析与项目执行能力。',
        'sections': [
            {
                'title': '实习经历',
                'projects': [
                    {
                        'name': '示例科技有限公司',
                        'form': 'Full',
                        'rows': [['成果', '核对 **12 份** 练习表并统一列名。']],
                    }
                ],
            }
        ],
        'skills': [['数据分析', '熟练使用 Excel 与 SQL']],
        'resources': resources,
        'resource_purpose': 'personal',
    }
    config = {'preset': 'STANDARD', 'values': {}}
    education = [
        {
            'school_id': 'edu-1',
            'school': '示例大学',
            'badge': '硕士',
            'major': '管理学',
            'degree': '硕士',
            'date': '2020.09 - 2023.06',
            'notes': ['完成练习数据分类'],
        }
    ]
    return content, config, education


class Wave2FontsAndProfileTest(unittest.TestCase):
    def test_profile_config_defaults_merge_and_validation(self):
        # 1. Missing file or None -> universal defaults (fresh copy)
        d_none = profile_config.load_profile(None)
        self.assertEqual(d_none, profile_config.DEFAULT_PROFILE)
        d_none['render']['require_photo'] = True
        self.assertFalse(profile_config.DEFAULT_PROFILE['render']['require_photo'])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'data'
            root.mkdir(parents=True)
            d_missing = profile_config.load_profile(root)
            self.assertEqual(d_missing, profile_config.DEFAULT_PROFILE)

            # 2. Valid 配置/profile.json -> deep-merged config
            cfg_file = root / profile_config.PROFILE_REL
            cfg_file.parent.mkdir(parents=True, exist_ok=True)
            cfg_file.write_text(
                json.dumps(
                    {
                        'schema_version': 1,
                        'render': {
                            'expected_fonts': {'font_w04': 'CustomFont Regular'},
                            'require_photo': True,
                        },
                        'checklist': {
                            'number_table_chapters': ['六'],
                        },
                        'legacy_exclude_prefixes': ['_archive/tmp_profile'],
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )
            loaded = profile_config.load_profile(root)
            self.assertEqual(loaded['render']['expected_fonts'], {'font_w04': 'CustomFont Regular'})
            self.assertTrue(loaded['render']['require_photo'])
            self.assertEqual(loaded['checklist']['number_table_chapters'], ['六'])
            # Default checklist keywords preserved by deep merge
            self.assertEqual(
                loaded['checklist']['number_table_title_keywords'],
                ['荣誉', '奖项', '获奖'],
            )
            self.assertEqual(loaded['legacy_exclude_prefixes'], ['_archive/tmp_profile'])

            # 3. Corrupt JSON -> ValueError
            cfg_file.write_text('{corrupt json', encoding='utf-8')
            with self.assertRaises(ValueError):
                profile_config.load_profile(root)

            # 4. Wrong schema_version or wrong section types -> ValueError
            cfg_file.write_text(json.dumps({'schema_version': 2}), encoding='utf-8')
            with self.assertRaises(ValueError):
                profile_config.load_profile(root)

            cfg_file.write_text(json.dumps({'render': 'not-a-dict'}), encoding='utf-8')
            with self.assertRaises(ValueError):
                profile_config.load_profile(root)

            cfg_file.write_text(json.dumps({'legacy_exclude_prefixes': [123]}), encoding='utf-8')
            with self.assertRaises(ValueError):
                profile_config.load_profile(root)

    def test_validate_font_names_and_custom_font_enforcement(self):
        names = {'font_w04': 'ArbitraryOpenFont Regular', 'font_w05': 'ArbitraryOpenFont Medium'}
        # Empty expected_fonts passes arbitrary custom font names for personal purpose
        render.validate_font_names(names, 'personal')
        render.validate_font_names(names, 'personal', expected_fonts={})
        render.validate_font_names(names, 'synthetic', expected_fonts={'font_w04': 'OtherFont'})

        # Configured expected_fonts accepts matching normalized names and rejects mismatches
        render.validate_font_names(
            names,
            'personal',
            expected_fonts={'font_w04': 'arbitraryopenfont-regular', 'font_w05': 'ArbitraryOpenFont Medium'},
        )
        with self.assertRaisesRegex(ValueError, 'font identity mismatch: font_w04'):
            render.validate_font_names(
                names,
                'personal',
                expected_fonts={'font_w04': 'FixtureSerif W04'},
            )

        # platform_font_failures still strictly enforces isCustomFont === True
        dom_fallback = {
            'platformFonts': [
                {
                    'nodeId': 1,
                    'fontWeight': '400',
                    'fonts': [{'postScriptName': 'ArbitraryOpenFont-Regular', 'glyphCount': 10, 'isCustomFont': False}],
                },
                {
                    'nodeId': 2,
                    'fontWeight': '500',
                    'fonts': [{'postScriptName': 'ArbitraryOpenFont-Medium', 'glyphCount': 10, 'isCustomFont': True}],
                },
            ]
        }
        fails = presentation.platform_font_failures(
            dom_fallback,
            {400: 'ArbitraryOpenFont Regular', 500: 'ArbitraryOpenFont Medium'},
        )
        self.assertTrue(any('not a custom embedded font' in f for f in fails))

    def test_shared_label_layout(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(presentation.pymupdf, 'Font'):
            root = Path(tmp)
            font = root / 'sample.ttf'
            font.write_bytes(b'FAKE-FONT')
            content, config, education = _sample_content_and_config(font, font)
            self.assertNotIn('label_layout', presentation.validate_config(config))
            default_html, *_ = presentation.generated_document(content, config, root, education=education)
            self.assertIn('<body class="density-standard">', default_html)
            shared = dict(config, label_layout='shared')
            self.assertEqual(presentation.validate_config(shared)['label_layout'], 'shared')
            html, *_ = presentation.generated_document(content, shared, root, education=education)
            self.assertIn('<body class="density-standard labels-shared">', html)
            for rule in ('body.labels-shared .proj-lines { table-layout: fixed; }',
                         'body.labels-shared .proj-label { width: 12mm; padding-right: 0; }',
                         'body.labels-shared .skill-label { width: 17mm; }'):
                self.assertIn(rule, html)
            for value in ('other', '', None, False):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, '^unknown label layout$'):
                    presentation.validate_config(dict(config, label_layout=value))

    def test_generated_document_optional_photo_and_missing_education_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            w04 = tmp_path / 'w04.ttf'
            w05 = tmp_path / 'w05.ttf'
            photo = tmp_path / 'photo.jpg'
            w04.write_bytes(b'FAKE-FONT-W04')
            w05.write_bytes(b'FAKE-FONT-W05')
            photo.write_bytes(b'\xff\xd8\xff\xe0FAKE-JPEG')

            fake_font = mock.MagicMock()
            fake_font.name = 'CustomTestFont'

            with mock.patch.object(presentation.pymupdf, 'Font', return_value=fake_font):
                # 1. Without photo key (require_photo=False default)
                content_no_photo, config, education = _sample_content_and_config(w04, w05, photo_path=None)
                raw, _, _, _, resources = presentation.generated_document(
                    content_no_photo, config, tmp_path, education=education, subset_fonts=True
                )
                self.assertNotIn('<div class="photo-wrap">', raw)
                self.assertNotIn('<img', raw)
                self.assertNotIn('photo', resources)
                self.assertEqual(resources['font_w04']['font_name'], 'CustomTestFont')
                self.assertIn('subset_reason', resources['font_w04'])

                parsed = presentation.PassiveMarkup()
                parsed.feed(raw)
                parsed.close()
                self.assertEqual(len(parsed.urls), 2)
                self.assertEqual(parsed.alts, [])

                # 2. With empty photo string ""
                content_empty_photo, _, _ = _sample_content_and_config(w04, w05, photo_path='')
                raw_empty, _, _, _, _ = presentation.generated_document(
                    content_empty_photo, config, tmp_path, education=education
                )
                self.assertNotIn('<div class="photo-wrap">', raw_empty)

                # 3. With photo present -> preserves exact .photo-wrap markup and 3 URLs
                content_with_photo, _, _ = _sample_content_and_config(w04, w05, photo_path=str(photo))
                raw_photo, _, _, _, res_photo = presentation.generated_document(
                    content_with_photo, config, tmp_path, education=education
                )
                self.assertIn('<div class="photo-wrap"><img alt="证件照" src="data:image/jpeg;base64,', raw_photo)
                self.assertIn('photo', res_photo)
                parsed_p = presentation.PassiveMarkup()
                parsed_p.feed(raw_photo)
                parsed_p.close()
                self.assertEqual(len(parsed_p.urls), 3)
                self.assertEqual(parsed_p.alts, ['证件照'])

                # 4. require_photo=True in profile.json rejects missing photo
                cfg_file = tmp_path / profile_config.PROFILE_REL
                cfg_file.parent.mkdir(parents=True, exist_ok=True)
                cfg_file.write_text(json.dumps({'render': {'require_photo': True}}), encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'photo'):
                    presentation.generated_document(content_no_photo, config, tmp_path, education=education)

                # 5. education=None raises ValueError cleanly (no NameError)
                with self.assertRaisesRegex(ValueError, 'explicit source-bound education required'):
                    presentation.generated_document(content_with_photo, config, tmp_path, education=None)

    def test_checklist_numbers_tables_by_keyword_or_configured_chapter(self):
        bg_chapter_six = """# 候选人背景

## 一、基本信息

| 字段 | 内容 |
| --- | --- |
| 姓名 | 测试人 |

## 六、所获荣誉与表彰

| 奖项 | 级别 |
| --- | --- |
| 国家奖学金 | 国家级 |

## 八、附表数据

| 项目 | 指标 |
| --- | --- |
| 专项A | 100 |
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'data'
            root.mkdir(parents=True)
            materials.initialize(root, '背景', bg_chapter_six)

            # Without profile.json: chapter 六 matches keyword '荣誉', chapter 八 is untouched
            res1 = materials.export_application_checklist(root)
            self.assertIn('| 序号 | 奖项 | 级别 |', res1['markdown'])
            self.assertIn('| 1 | 国家奖学金 | 国家级 |', res1['markdown'])
            self.assertIn('| 项目 | 指标 |', res1['markdown'])
            self.assertNotIn('| 序号 | 项目 | 指标 |', res1['markdown'])

            # With profile.json configuring chapter '八' in number_table_chapters
            cfg_file = root / profile_config.PROFILE_REL
            cfg_file.parent.mkdir(parents=True, exist_ok=True)
            cfg_file.write_text(
                json.dumps({'checklist': {'number_table_chapters': ['八'], 'number_table_title_keywords': []}}),
                encoding='utf-8',
            )
            res2 = materials.export_application_checklist(root)
            self.assertIn('| 序号 | 项目 | 指标 |', res2['markdown'])
            self.assertIn('| 1 | 专项A | 100 |', res2['markdown'])
            self.assertNotIn('| 序号 | 奖项 | 级别 |', res2['markdown'])

    def test_webcopy_generic_default_vs_profile_configured_rules(self):
        bg_text = """# 候选人

## 二、教育经历

### 2.2 示例学院｜本科

- 完成示例制图培训。

## 八、证书与培训

### 8.2 专项培训

- 示例制图培训结业。
"""
        wc_text = """# 网申直填库

## 二、教育经历

### 2.2 本科阶段

- **【直填概述｜100 字以内】**：
  本科期间完成示例制图培训并获优秀学员。
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'data'
            root.mkdir(parents=True)
            materials.initialize(root, '背景', bg_text)
            wc_path = root / webcopy.DEFAULT_WEBCOPY_REL
            wc_path.parent.mkdir(parents=True, exist_ok=True)
            wc_path.write_text(wc_text, encoding='utf-8')

            # 1. No profile.json -> strictly 1-to-1 matching, 8.2 is reported missing (no hardcoded magic)
            st_default = webcopy.status(root)
            self.assertEqual([m['source_id'] for m in st_default['coverage']['missing_in_webcopy']], ['8.2'])
            self.assertEqual(st_default['coverage']['merged_in_other_entries'], [])

            # 2. Configure merged_entry_rules in profile.json -> 8.2 recognized as covered by 2.2
            cfg_file = root / profile_config.PROFILE_REL
            cfg_file.parent.mkdir(parents=True, exist_ok=True)
            cfg_file.write_text(
                json.dumps(
                    {
                        'webcopy': {
                            'merged_entry_rules': [
                                {
                                    'source_id': '8.2',
                                    'keyword': '示例制图培训',
                                    'target_webcopy_ids': ['2.2'],
                                    'note': '培训已并入本科教育条目',
                                }
                            ]
                        }
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )
            st_configured = webcopy.status(root)
            self.assertEqual(st_configured['coverage']['missing_in_webcopy'], [])
            self.assertEqual(len(st_configured['coverage']['merged_in_other_entries']), 1)
            self.assertEqual(
                st_configured['coverage']['merged_in_other_entries'][0]['covered_by_webcopy_ids'],
                ['2.2'],
            )

    def test_legacy_runtime_path_removes_personal_hardcoding_and_uses_profile(self):
        old_personal_path = Path('_archive/旧工作区草稿与实验/_render_tmp/edge-profile/Default/Cache')
        # Without extra_prefixes, old personal path is no longer hardcoded
        self.assertFalse(legacy.runtime_path(old_personal_path))
        # Generic runtime names are still excluded
        self.assertTrue(legacy.runtime_path(Path('foo/__pycache__/bar.pyc')))
        self.assertTrue(legacy.runtime_path(Path('foo/chrome-profile-1/data')))
        # Passing extra_prefixes matches configured prefix
        self.assertTrue(
            legacy.runtime_path(
                old_personal_path,
                extra_prefixes=['_archive/旧工作区草稿与实验/_render_tmp/edge-profile'],
            )
        )

        # Verify register_local with skip_runtime=True respects profile.json legacy_exclude_prefixes
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'data'
            root.mkdir(parents=True)
            keep_file = root / 'archive' / 'keep' / 'note.md'
            skip_file = root / 'archive' / 'scratch_render' / 'temp.txt'
            keep_file.parent.mkdir(parents=True, exist_ok=True)
            skip_file.parent.mkdir(parents=True, exist_ok=True)
            keep_file.write_text('keep', encoding='utf-8')
            skip_file.write_text('skip', encoding='utf-8')

            cfg_file = root / profile_config.PROFILE_REL
            cfg_file.parent.mkdir(parents=True, exist_ok=True)
            cfg_file.write_text(
                json.dumps({'legacy_exclude_prefixes': ['archive/scratch_render']}),
                encoding='utf-8',
            )
            rows = legacy.register_local(
                root,
                [{'path': str(root / 'archive'), 'id': 'arch-1'}],
                skip_runtime=True,
            )
            registered_paths = [r['path'] for r in rows]
            self.assertEqual(registered_paths, ['archive/keep/note.md'])

    def test_subset_font_bytes_detailed_reasons(self):
        # 1. Empty font bytes
        out, ok, reason = assets.subset_font_bytes_detailed(b'', 'abc')
        self.assertEqual((out, ok, reason), (b'', False, 'empty_font'))

        # 2. fontTools unavailable
        with mock.patch.object(assets, 'font_subset_capability', return_value={'available': False, 'backend': None}):
            out, ok, reason = assets.subset_font_bytes_detailed(b'FONTBYTES', 'abc')
            self.assertEqual((out, ok, reason), (b'FONTBYTES', False, 'fonttools_unavailable'))

        # 3. Simulated fontTools available: test not_smaller, identity_mismatch, and success
        fake_ft_mod = types.ModuleType('fontTools')
        fake_subset_mod = types.ModuleType('fontTools.subset')
        fake_ttlib_mod = types.ModuleType('fontTools.ttLib')

        class FakeOptions:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        class FakeSubsetter:
            def __init__(self, options=None):
                self.options = options

            def populate(self, text=''):
                pass

            def subset(self, font):
                pass

        fake_subset_mod.Options = FakeOptions
        fake_subset_mod.Subsetter = FakeSubsetter

        def _run_with_fake_fonttools(input_bytes, saved_bytes, orig_font_name, sub_font_name):
            class FakeTTFont:
                def __init__(self, stream):
                    pass

                def save(self, out_stream):
                    out_stream.write(saved_bytes)

            fake_ttlib_mod.TTFont = FakeTTFont

            def fake_pymupdf_font(*, fontbuffer):
                f = mock.MagicMock()
                f.name = orig_font_name if bytes(fontbuffer) == input_bytes else sub_font_name
                return f

            with (
                mock.patch.object(assets, 'font_subset_capability', return_value={'available': True, 'backend': 'fontTools'}),
                mock.patch.dict(
                    sys.modules,
                    {
                        'fontTools': fake_ft_mod,
                        'fontTools.subset': fake_subset_mod,
                        'fontTools.ttLib': fake_ttlib_mod,
                    },
                ),
                mock.patch('pymupdf.Font', side_effect=fake_pymupdf_font),
            ):
                return assets.subset_font_bytes_detailed(input_bytes, '测试文本')

        # 3a. Subset output not smaller than input
        out, ok, reason = _run_with_fake_fonttools(b'1234', b'123456', 'TestFont W04', 'TestFont W04')
        self.assertFalse(ok)
        self.assertEqual(reason, 'not_smaller')
        self.assertEqual(out, b'1234')

        # 3b. Subset output changed internal font identity
        out, ok, reason = _run_with_fake_fonttools(b'12345678', b'1234', 'TestFont W04', 'CorruptedFont')
        self.assertFalse(ok)
        self.assertEqual(reason, 'identity_mismatch')
        self.assertEqual(out, b'12345678')

        # 3c. Subset succeeds
        out, ok, reason = _run_with_fake_fonttools(b'12345678', b'1234', 'TestFont W04', 'TestFont W04')
        self.assertTrue(ok)
        self.assertIsNone(reason)
        self.assertEqual(out, b'1234')


if __name__ == '__main__':
    unittest.main()
