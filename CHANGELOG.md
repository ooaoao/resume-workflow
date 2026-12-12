# 版本记录

## v0.4.0

### 新增与改进

- 用 `job list --q` 全文检索岗位，支持按公司、批次和 JD 完整度过滤。SQLite 索引可以从业务文件重建。
- 用 `workspace open --summary` 查看任务、待复核项和交付数量。日常快速检查可用 `workspace doctor --fast`，迁移时仍建议完整检查。
- 个人字体、照片要求和网申映射可选配。支持字体子集化、无照片布局，以及中英文共享标签列宽。
- 用 `webcopy status` 查阅网申素材更新提示，`webcopy export-payload` 导出结构化文案。
- `compact-archive` 默认只估算历史 HTML 和资源可节省的空间。显式指定 `--apply` 才会改写归档及关联校验信息。请先备份并检查估算报告。
- 保留服务运营与数据质量两套离线演练，覆盖筛选、制稿、生成 PDF、从保存点恢复和继续改稿。

### 从 v0.1.0 升级

**进度登记有变化。** `record create`、`record update` 已移除。旧业务记录可用 `record list`、`record open <ID>` 查阅，`prepared` 仅表示准备材料。需要写入进度的脚本请先改用自己的跟踪工具。引用候选人证明的筛选输入（`fact_ref.kind = "source"`）需明确标注 `fact_basis = "candidate-proof"`。请先核实证据属于候选人，再添加标注。

保留旧程序和原始数据根，按 [README](README.md) 在新目录安装新版。先用副本核对，下面的 PowerShell 示例沿用安装时的 `$py`，在新版源码目录运行。备份目录和恢复目录须分别选择原数据根以外的新位置。

```powershell
$original = Read-Host '输入 v0.1.0 数据根的绝对路径'
if (!(Test-Path -LiteralPath $original -PathType Container)) { throw '找不到原数据根' }
$backup = Join-Path (Split-Path -Parent $original) 'resume-backup-v010'
$copy = Join-Path (Split-Path -Parent $original) 'resume-data-v040'
if ((Test-Path -LiteralPath $backup) -or (Test-Path -LiteralPath $copy)) { throw '请另选备份和恢复目录' }
& $py -B -m resume_workflow --data-root $original backup $backup
if ($LASTEXITCODE) { throw '备份失败' }
& $py -B -m resume_workflow --data-root $copy restore $backup
if ($LASTEXITCODE) { throw '恢复失败' }
& $py -B -m resume_workflow --data-root $copy index rebuild
if ($LASTEXITCODE) { throw '重建索引失败' }
& $py -B -m resume_workflow --data-root $copy workspace doctor
& $py -B -m resume_workflow --data-root $copy workspace open --summary
```

对照旧版检查岗位、任务版本、交付文件和历史记录。确认无误后，在尚未绑定数据根的新版程序目录运行 `& $py -B -m resume_workflow --data-root $copy workspace init`。如有异常，保留两份目录，继续用旧程序和原始数据根。详见[备份与恢复](docs/migration-and-recovery.md)。

## v0.1.0

首个公开版本，面向 Windows 本地使用。

- 接收岗位原文与个人资料，记录筛选判断，保存简历草稿和版本。
- 通过本地浏览器生成单页 A4 PDF，支持打开已有稿件、记录进度和恢复后续办。
- 提供服务运营和数据质量两份虚构示例，以及一次可离线完成的岗位导入练习。

感谢 [Kami](https://github.com/tw93/Kami) 提供简历排版参考，保留其 [MIT 许可证](LICENSE-KAMI.txt)。

先看 [使用说明](README.md)。发行只带源码、说明、虚构样例与有许可证的字体；真实网申和模型接入由使用者自行选择。
