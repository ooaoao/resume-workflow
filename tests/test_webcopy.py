"""网申直填库同步雷达、精确字数质检与按需取词单元测试。"""
import json
import tempfile
import unittest
from pathlib import Path

from resume_workflow import cli, doctor, materials, profile_config, recovery, webcopy


SAMPLE_BG = """# 测试候选人

## 一、基本信息

| 字段 | 内容 |
| --- | --- |
| 姓名 | 测试候选人 |

## 二、教育经历

### 2.1 示例大学｜统计学｜硕士

**2020.09 - 2023.06**

- 完成样本分类课程。

### 2.2 示例学院｜信息管理｜本科

**2016.09 - 2020.06**

- 曾获校级荣誉。

## 三、实习与工作经历

### 3.1 示例科技有限公司

**2022.06 - 2022.07｜运营助理**

- 核对 12 份练习表，列出 3 处差异。

## 五、校园经历

### 5.4 拼图社

**2020.10 - 2021.10｜小组成员**

- 获校级二等奖。

## 七、奖项荣誉

| 奖项 | 级别 | 时间 | 主办 | 角色 |
| --- | --- | --- | --- | --- |
| 优秀研究生 | 校级 | 2021 | 示例大学 | 个人 |

## 八、证书与技能

### 8.1 证书

| 证书 | 成绩 | 时间 |
| --- | --- | --- |
| 示例测验 | 合格 | 2021.02 |

### 8.2 培训

- 示例制图培训结业。

### 8.3 技能与工具

- Excel 数据统计。

## 九、个人兴趣

- 喜欢阅读与折纸。
"""

SAMPLE_WEBCOPY = """# 网申直填专用版

## 一、个人基础信息与求职意向

### 1.1 核心身份与联系信息

| 网申字段 | 标准填写内容 | 备注 |
| --- | --- | --- |
| 姓名 | 测试候选人 | — |
| 微信号 | `【待补充：微信号】` | — |

### 1.2 求职意向预设

| 网申字段 | 标准填写内容 |
| --- | --- |
| 期望城市 | 示例城 |### 1.3 家庭成员与紧急联系人

- **紧急联系人**：测试父亲｜[示例电话]

## 二、教育背景

### 2.1 硕士阶段

| 字段 | 内容 |
| --- | --- |
| 学校名称 | 示例大学 |

- **硕士阶段综合概述（直填文本｜约 40 字）**：
  完成课程练习，承担例表分类与分组检查。

### 2.2 本科阶段

| 字段 | 内容 |
| --- | --- |
| 学校名称 | 示例学院 |

- **本科阶段综合概述（直填文本｜100 字以内｜40 字符）**：
  本科结业于示例制图培训并获校级荣誉，扎实完成专业基础训练。

## 三、实习与工作经历

### 3.1 示例科技有限公司

| 网申字段 | 标准填写内容 |
| --- | --- |
| 公司全称 | 示例科技有限公司 |

- **【标准详版｜约 120 字，适合 Moka】**：
  1. 对照示例清单逐项检查 12 份练习表，整理重复的列名。
  2. 标注 3 处差异，编写统一命名说明，并将变更记录交给复核员。

- **【精简短版｜适合 50-80 字限额系统】**：
  核对 12 份练习表，标注 3 处差异并统一列名。

## 五、校园经历

### 5.4 拼图社

- **【直填正文｜约 30 字】**：
  参加校级拼图比赛获二等奖，负责图块清点和轮次安排。

## 七、奖项荣誉

| 序号 | 奖项 | 级别 | 时间 | 主办 | 角色 |
| --- | --- | --- | --- | --- | --- |
| 1 | 优秀研究生 | 校级 | 2021 | 示例大学 | 个人 |

## 八、资格证书与技能

### 8.1 资格证书

| 证书 | 成绩 | 时间 |
| --- | --- | --- |
| 示例测验 | 合格 | 2021.02 |

### 8.2 技能标签库

| 技能 | 熟练度 | 用途 |
| --- | --- | --- |
| Excel | 熟练 | 数据统计 |

## 九、个人兴趣直填库

### 9.1 体育运动

- **【直填文本｜20 字以内】**：
  参加校园读书交流活动并定期与同学分享阅读笔记。

## 十、自我评价预答库

### 10.1 自我评价

- **【100 字以内｜34 字符】**：
  示例大学硕士在读，有商业运营及数据整理实战经验，具备跨团队协作与推进能力。

### 10.2 高频开放题

#### 问题 1：跨专业求职原因？
- **【直填参考回答】**：
  在多项真实运营实习与项目实战中验证了自身跨界迁移和落地交付能力。
"""


SAMPLE_PROFILE = {
    'schema_version': 1,
    'webcopy': {
        'entry_mappings': {
            '1': ['1.1', '1.2', '1.3'],
            '8.3': ['8.2'],
            '9': ['9.1', '9.2', '9.3', '9.4'],
        },
        'merged_entry_rules': [
            {
                'source_id': '8.2',
                'keyword': '示例制图培训',
                'target_webcopy_ids': ['2.2', '7'],
                'note': '培训经历已并入对应教育与荣誉条目',
            }
        ],
        'core_experience_prefixes': ['2.1', '2.2', '3.', '4.', '5.', '6.'],
        'summary_entry_ids': ['10.1', '10.2'],
    },
}


class WebcopyTest(unittest.TestCase):
    def _init_root(self, tmp_path: Path):
        root = tmp_path / 'data'
        root.mkdir(parents=True)
        cfg_path = root / profile_config.PROFILE_REL
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(SAMPLE_PROFILE, ensure_ascii=False, indent=2), encoding='utf-8')
        bg = materials.initialize(root, '背景', SAMPLE_BG)
        wc_path = root / webcopy.DEFAULT_WEBCOPY_REL
        wc_path.parent.mkdir(parents=True, exist_ok=True)
        wc_path.write_text(SAMPLE_WEBCOPY, encoding='utf-8')
        return root, bg, wc_path

    def test_parse_webcopy_snippets_char_counts_todos_and_glued_heading(self):
        parsed = webcopy.parse_webcopy(SAMPLE_WEBCOPY)
        # 粘连标题 `### 1.3` 应被格式健检立即捕获
        self.assertEqual(len(parsed['format_issues']), 1)
        self.assertEqual(parsed['format_issues'][0]['code'], 'heading_glued_to_table')

        # 应识别出 【待补充：微信号】
        self.assertEqual(len(parsed['todos']), 1)
        self.assertEqual(parsed['todos'][0]['placeholder'], '【待补充：微信号】')

        # 检查精确字数和超限检测（9.1 只有 20 字以内限额却写了 22 字）
        over = [s for s in parsed['snippets'] if s['exceeds_limit']]
        self.assertEqual(len(over), 1)
        self.assertEqual(over[0]['entry_id'], '9.1')
        self.assertEqual(over[0]['claimed_limit'], 20)
        self.assertGreater(over[0]['char_count'], 20)

        # 检查 3.1 详版与短版和 10.2 问题标签是否正确抽取
        s31 = [s for s in parsed['snippets'] if s['entry_id'] == '3.1']
        self.assertEqual(len(s31), 2)
        self.assertEqual(s31[0]['char_count'], len(s31[0]['text']))
        s102 = [s for s in parsed['snippets'] if s['entry_id'] == '10.2']
        self.assertEqual(len(s102), 1)
        self.assertIn('跨专业求职原因', s102[0]['question'])

    def test_sync_radar_targeted_staleness_and_incremental_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, bg0, wc_path = self._init_root(Path(tmp))
            # 修复粘连标题后再建基线
            wc_path.write_text(
                SAMPLE_WEBCOPY.replace('|### 1.3 家庭成员与紧急联系人', '|\n\n### 1.3 家庭成员与紧急联系人'),
                encoding='utf-8',
            )
            st0 = webcopy.status(root)
            self.assertFalse(st0['sync']['initialized'])
            self.assertEqual(st0['quality']['format_issues_count'], 0)
            self.assertEqual(st0['coverage']['missing_in_webcopy'], [])
            self.assertEqual(len(st0['coverage']['merged_in_other_entries']), 1)

            # 全量建立同步基线
            synced = webcopy.sync_baseline(root, actor='candidate')
            self.assertEqual(synced['mode'], 'full')
            self.assertEqual(synced['status_after']['stale_count'], 0)

            # 修改背景 3.1 和 5.4，不动其他段落
            bg_v2 = (
                SAMPLE_BG
                .replace('- 核对 12 份练习表，列出 3 处差异。', '- 核对 15 份练习表，列出 3 处差异。')
                .replace('- 获校级二等奖。', '- 连续两届获校级二等奖。')
            )
            materials.write_material(root, '背景', bg0['revision'], bg_v2)

            st1 = webcopy.status(root)
            self.assertTrue(st1['sync']['initialized'])
            stale_ids = {item['source_id']: item for item in st1['sync']['stale_entries']}
            self.assertEqual(set(stale_ids), {'3.1', '5.4'})
            self.assertEqual(stale_ids['3.1']['change'], 'modified')
            self.assertEqual(stale_ids['3.1']['affected_webcopy_ids'], ['3.1'])
            # 核心经历变化会温柔提醒复核 10.1/10.2
            self.assertEqual(len(st1['sync']['advisories']), 1)

            # 仅增量同步 3.1，5.4 必须仍然保持过期提示
            inc = webcopy.sync_baseline(root, entries=['3.1'], actor='candidate')
            self.assertEqual(inc['mode'], 'incremental')
            self.assertEqual([item['source_id'] for item in inc['status_after']['stale_entries']], ['5.4'])

    def test_show_snippets_by_entry_and_max_chars(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, _, wc_path = self._init_root(Path(tmp))
            wc_path.write_text(
                SAMPLE_WEBCOPY.replace('|### 1.3 家庭成员与紧急联系人', '|\n\n### 1.3 家庭成员与紧急联系人'),
                encoding='utf-8',
            )
            by_entry = webcopy.show_snippets(root, entry_id='3.1')
            self.assertEqual(by_entry['count'], 1)
            self.assertEqual(len(by_entry['items'][0]['fields']), 1)
            self.assertEqual(len(by_entry['items'][0]['snippets']), 2)

            # 通过大类父 ID `1` 自动展开 `1.1`, `1.2`, `1.3`
            parent_lookup = webcopy.show_snippets(root, entry_id='1')
            self.assertEqual([item['id'] for item in parent_lookup['items']], ['1.1', '1.2', '1.3'])

            budget = webcopy.show_snippets(root, entry_id='3.1', max_chars=40)
            self.assertEqual(len(budget['items'][0]['snippets']), 1)
            self.assertIn('精简短版', budget['items'][0]['snippets'][0]['label'])

    def test_checkpoint_includes_webcopy_sync_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root, _, _ = self._init_root(tmp_path)
            webcopy.sync_baseline(root, actor='candidate')

            ckpt = tmp_path / 'ckpt'
            recovery.checkpoint(root, ckpt)
            restored = tmp_path / 'restored'
            restored.mkdir()
            recovery.restore_checkpoint(ckpt, restored)
            self.assertTrue((restored / webcopy.SYNC_STATE_REL).is_file())
            self.assertEqual(webcopy.status(restored)['sync']['stale_count'], 0)

    def test_cli_webcopy_and_doctor_integration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, _, _ = self._init_root(Path(tmp))
            st_cli = cli.execute(cli.parser().parse_args(['--data-root', str(root), 'webcopy', 'status']))
            self.assertEqual(st_cli['quality']['format_issues_count'], 1)

            sync_cli = cli.execute(cli.parser().parse_args(['--data-root', str(root), 'webcopy', 'sync', '--actor', 'tester']))
            self.assertEqual(sync_cli['mode'], 'full')

            show_cli = cli.execute(cli.parser().parse_args(['--data-root', str(root), 'webcopy', 'show', '--entry', '10.1']))
            self.assertEqual(show_cli['items'][0]['snippets'][0]['char_count'], len(show_cli['items'][0]['snippets'][0]['text']))

            diag = doctor.diagnose(root)
            self.assertIn('webcopy', diag)
            self.assertTrue(diag['webcopy']['sync_initialized'])
            self.assertEqual(diag['webcopy']['format_issues_count'], 1)
