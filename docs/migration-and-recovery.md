# 数据迁移、多工作区合并与容灾恢复指南

本文档说明本系统的文件单一真理源（File-SSOT）容灾边界、备份/保存点机制、多工作区归并、旧库迁移以及无损瘦身方法。

---

## 1. 架构前提与派生索引排除规则

- **唯一真相源**：`<data_root>` 下的 Markdown / JSON 业务文件永远是唯一权威数据。
- **派生索引**：`<data_root>/索引/workspace.db`（及 `-wal`、`-shm`、`-journal` 旁文件）仅用于加速检索。`backup`、`checkpoint`、`restore` 与 `workspace merge` **均自动排除这些派生文件**，避免 SQLite 锁冲突与无意义二进制差异。恢复或合并后，运行 `resume-workflow index rebuild`（或在首次查询时由系统自动触发）即可秒级重建。

---

## 2. 备份、保存点与恢复

### 2.1 完整物理备份（`backup`）
复制数据根内全部业务文件与历史原件，适合跨盘灾难备份或换机：
```bash
resume-workflow backup /path/to/backup-snapshot
```

### 2.2 轻量保存点（`checkpoint`）
保存新版业务状态及被引用的关键原件（不重复拷贝巨量未引用的历史基线原件），适合高频留痕：
```bash
resume-workflow checkpoint /path/to/checkpoint-dir
```

### 2.3 还原（`restore`）与中断续做（`resume`）
`restore` 自动识别目标是完整备份还是 `checkpoint` 保存点；恢复 `checkpoint` 时通过分块事务（`commit_chunked`）与 `.restoring` 标记保证断点可续做且不静默覆盖既有冲突文件：
```bash
resume-workflow restore /path/to/checkpoint-or-backup
resume-workflow index rebuild --full
```
如遇异常中断遗留 `.pending` / `.preparing` 事务或部分保存冲突：
```bash
resume-workflow resume
# 核查保留的 before/after/current 后，如需保留当前磁盘文件：
resume-workflow resume --resolve <conflict_id> --keep-current
```

---

## 3. 多工作区归并（`workspace merge`）

通过规格文件执行显式归并（`mode: "merge"`）或来源隔离保全（`mode: "preserve-source"`）：
```bash
resume-workflow workspace merge <merge_id> --spec merge_spec.json
```
- **复制前全量预检**：自动追踪迁入任务的 `content.json.resources`（含 `资产池/`）、审查报告与历史申请报告，缺失依赖在写入前即阻断；跨平铺/分桶布局的重复 `job_id` 同样提前拦截。
- **冲突保护**：同名 `主资料/*.md`、`网申资料/` 直填库成对文件与 `配置/profile.json` 发生字节分叉时，直接返回 `status: "conflict"` 且零写入，拒绝静默覆盖手改内容。

---

## 4. 旧数据根迁入（`legacy migrate`）

在旧资料根就地登记历史原件并迁入业务对象，通过规格 JSON 指定 `mode: "in-place"`：
```bash
resume-workflow legacy inspect /path/to/old-root
resume-workflow legacy migrate <migration_id> --spec migrate_spec.json
```

---

## 5. 无损存储瘦身

默认仅执行只读 dry-run 盘点，确认无误后再加 `--apply` 落盘：
```bash
# 1. 旧内联 evidence 哈希去重（带逐条等价性验证）
resume-workflow compact-evidence
resume-workflow compact-evidence --apply

# 2. 未锁定草稿版本的重复字体/照片去重迁入 资产池/（绝不改动已锁定或已交付版本）
resume-workflow compact-assets
resume-workflow compact-assets --apply
```
