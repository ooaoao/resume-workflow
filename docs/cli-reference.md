# CLI 命令与参数完整参考手册 (v0.4.0)

所有命令均可通过 `resume-workflow`、`python -B -m resume_workflow` 或 Windows 根目录 `./workflow.ps1` 调用，并支持全局选项 `--data-root <dir>` 与 `--workspace <workspace.json>`。所有命令默认输出结构化 JSON。

---

## 1. 工作区、版本与运维

| 命令 | 参数 | 说明 |
|---|---|---|
| `version` | 无 | 输出当前程序版本号（`0.4.0`）与运行元信息 |
| `platforms` | `[--name <platform>]` | 查看内置招聘平台声明式适配规则 |
| `status` | 无 | 查看挂起事务，或查看当前任务、已交付项与未决保存冲突（只读） |
| `workspace init` | 需配合全局 `--data-root <dir>` | 绑定 `workspace.json` 并创建数据根下的 `配置/`、`主资料/` 和 `网申资料/` |
| `workspace open` | `[--summary]` | 默认返回完整工作区概览。`--summary` 输出主资料路径及存在状态、各状态任务数、待复核数、交付数、参照数、历史任务数和网申资料状态 |
| `workspace doctor` | `[--fast] [--suggest-links]` | 默认执行全库只读健康巡检，非法路径列在 `invalid_paths`。`--fast` 使用岗位索引并跳过深层文件和资产检查 |
| `workspace merge` | `<id> --spec <spec.json>` | 归并或以 `preserve-source` 模式接入另一份新版数据根 |
| `resume` | `[--resolve <conflict_id> --keep-current]` | 恢复挂起事务或显式确认保留当前文件以解除部分保存冲突 |
| `compact-evidence` | `[--apply]` | 证据哈希无损去重（默认 dry-run 只读盘点，加 `--apply` 执行） |
| `compact-assets` | `[--apply]` | 未锁定草稿版本的重复资源迁入 `资产池/`（默认 dry-run） |
| `compact-archive` | `[--dry-run \| --apply] [--include-sources]` | 默认只读盘点任务修订和交付包，可处理已有绑定的归档 |

`resume-workflow --data-root <资料根> compact-archive` 在内存中试算实际 WOFF2 子集和去重结果。显式传入 `--dry-run` 效果相同。超过 5 MiB 的 `resume.html` 仅替换样式表中 `@font-face` 的内嵌 TTF/OTF 及相应的 `format()` 声明。字形覆盖正文、属性、CSS 生成内容、可见 ASCII 和常用中文标点。重复的本地字体或照片按 SHA-256 和扩展名存入 `资产池/`，预览图和依据快照保留原位。

`--apply` 持有工作区锁，逐修订核对 HTML/PDF 绑定、独审记录及报告摘要、交付登记和实际文件。任务及其已交付副本共用一笔可恢复事务，包括更新资源引用、删除已迁移副本以及写入各目录的 `compaction_audit.json`。审计按次保留原路径、原 SHA-256、原字节数、新摘要和迁入池的路径。字体转换失败或摘要不匹配时整组跳过，原因见 `skipped`、`errors`；存在错误时命令退出码为 3，其余有效修订仍可处理。

`--include-sources` 扩展到 `来源保存/` 的独立归档及其中的工作区。带有原始快照清单的来源仅盘点，单列在 `skipped` 中，保留其逐字节恢复能力。`optimized_files` 为可替换 HTML 数和可迁移本地资源副本数之和。`estimated_saved_bytes` 按文件逻辑字节计净额，扣除新增池文件、审计和绑定元数据开销；换算十进制 GB 时除以 1,000,000,000。

`status` 发现 `.pending/` 或 `.preparing/` 下有挂起事务，或存在 `.restoring` 时，返回 `status: needs_resume` 和 `pending_transactions`。保存事务用 `resume` 恢复。检查点恢复中断时，使用原检查点重跑 `restore`。

`workspace open --summary` 的任务计数覆盖全部当前任务。`recent_tasks` 和 `attention_tasks` 各列出最近三项，后者包含资料或 JD 发生变化、清单损坏或当前版本不可用的任务。`任务.json` 或当前版本的 `作品.json` 损坏时，该任务显示为 `unavailable`，并附简短错误信息，其余任务继续汇总。这两份清单均须为 JSON 对象。任务缺少 `status` 时采用 `adoption`，缺少有效更新时间时按任务文件修改时间排序。历史任务和质量参照按登记清单计数。

`workspace doctor --fast` 保留事务、索引、历史记录和当前任务版本文件检查。`mode: "fast"` 下的健康结论只覆盖已执行的检查。快速巡检核对平铺和批次目录中每个 `岗位.json` 的指纹，包括相对路径、纳秒级修改时间和字节大小。遇到符号链接时，将路径记入 `invalid_paths` 并跳过。索引有效且全部指纹一致时，岗位总数、JD 状态分布及 `--suggest-links` 的候选岗位来自只读索引。岗位内容和缺失字段由完整巡检检查，快速模式的 `jobs.with_missing_fields` 始终为 `null`。

即使岗位总数相同，只要指纹不一致，`jobs.source` 就为 `index_mismatch`。索引缺失、已标记过期、版本失配或不可读时，该字段为 `index_unavailable`。两种情况均将 `jobs.total` 和 `jobs.jd_status` 置为 `null`，在 `issue_count` 中计入一项问题，并提示运行 `index rebuild`。

`tasks.skipped` 列出跳过的任务检查。`assets.skipped` 为 `true` 时，资产池文件数与字节数、任务和交付资源的总字节数与重复字节数、HTML 总字节数、可迁移与已锁定版本数均为 `null`。字体子集能力 `font_subset_available`、字体提示 `font_subset_hint` 和资产整理提示 `hint` 仍正常返回。

---

## 2. SQLite 派生索引 (`index`)

`索引/workspace.db` 为可随时删除与重建的派生索引（WAL + FTS5），不取代 Markdown / JSON 文件作为真相源。

| 命令 | 参数 | 说明 |
|---|---|---|
| `index status` | 无 | 纯只读检查索引是否存在、`schema_version`、各表行数与文件大小（不创建 DB） |
| `index rebuild` | `[--full]` | 按 `mtime_ns/file_size` 增量同步索引；加 `--full` 强制重建全部表与 FTS5 |

---

## 3. 岗位管理与入池 (`job`)

支持旧平铺布局（`岗位/<id>/`）与新批次分桶布局（`岗位/批次/<batch>/<id>/`），新导入岗位默认不创建空 `备注.md`（懒创建）。

| 命令 | 参数 | 说明 |
|---|---|---|
| `job import` | `--id <id> --jd <file> [--metadata <json>]` 或 `--pool <pool.json>` | 导入单岗或批次岗位池（批次导入走分块事务与分桶落盘） |
| `job ingest` | `--source <dir> [--ids <file>] [--id-prefix <p>] [--actor <a>] [--jd-status <s\>]` | 导入标准化 Markdown+YAML 采集包（逐岗校验完整性与对齐） |
| `job list` | `[--summary] [--company <c>] [--batch <b>] [--jd-status <s\>] [--availability <a>] [--q <query>]` | 走 `workspace.db` 过滤或 FTS5 全文检索岗位；`jd-status` 取值：`全文` / `部分` / `摘要` / `UNKNOWN` |
| `job open` | `<id>` | 打开岗位元数据（支持历史句柄 `<source>::<id>`） |
| `job overview` | `<id>` | 只读聚合展示岗位 JD、筛选失效状态、定制任务、交付与历史记录 |
| `job update` | `<id> --spec <spec.json>` | 更新岗位在招状态或补充元数据 |
| `job select` | `<ids...> [--mode parallel\|ordered]` | 记录用户显式选岗清单 |
| `job policy` | `<id> --spec <spec.json>` | 登记跨岗共享招聘政策/共同条件 |
| `job policy-open` | `<id>` | 读取已登记的共同条件 JSON |

历史采集岗位的 `availability` 默认为 `UNKNOWN`，检索历史岗位池时默认省略 `--availability active`。

---

## 4. 主资料与事实补充 (`material` / `supplement`)

| 命令 | 参数 | 说明 |
|---|---|---|
| `material init` | `<name> --file <md>` | 初始化主资料（`背景`/`兴趣`/`偏好`）或岗位备注（`岗位/<id>/备注`） |
| `material read` | `<name>` | 显式读取并接收当前磁盘修改为新版本基线 |
| `material update` | `<name> --file <md> --base-revision <rev>` | 基于 `base_revision` 三方合并更新（冲突保留 `base`/`current`/`proposed`） |
| `material search` | `<query> [--names <n...>]` | 纯只读字面检索（不写盘、不加写锁） |
| `material entries` | `[name]` | 提取 `##`/`###` 稳定条目 ID 与内容哈希（默认 `背景`） |
| `material checklist` | `[--name <name>] [--output <md>]` | 按 `配置/profile.json` 或章节关键词派生只读网申核对清单 |
| `material reindex` | `[--names <n...>]` | 显式接收指定主资料当前文本并返回版本号 |
| `supplement add` | `<id> --spec <spec.json>` | 登记有据事实补充提案（校验必填 `proposed_text`） |
| `supplement revise` | `<id> --spec <spec.json>` | 修订待应用补充单 |
| `supplement apply` | `<id>` | 将已确认补充单三方合并写回主资料 |
| `supplement show` | `<id>` | 查看补充单详情 |

`material search` 和 `material reindex` 省略 `--names` 时只处理存在的正式主资料（背景、兴趣、偏好）。`supplement apply` 发现引用的证据已变化时返回 `status: conflict`，并在 `needs_review` 中列出变化。

---

## 5. 筛岗与资格判定 (`screen`)

| 命令 | 参数 | 说明 |
|---|---|---|
| `screen create` | `<id> --jobs <jobs.json>` | 创建有界筛选案 |
| `screen brief` | `<id> [--materials <names...>]` | 去重导出筛选案全部 JD 与主资料输入 |
| `screen record` | `<id> --spec <spec.json>` | 记录基于原文引用的三态资格/匹配/深研判断（禁止统一加权分） |
| `screen compare` | `<id> --spec <spec.json>` | 记录多岗横向取舍比较 |
| `screen select` | `<id> --jobs <jobs.json> --mode parallel\|ordered [--comparison <cid>] [--spec <json>]` | 记录筛选案选择结果 |
| `screen status` | `<id>` | 只读评估资格、比较与选择在当前事实/JD 下的失效状态 |

---

## 6. 简历制作、渲染、审查与正式交付 (`task` / `render` / `review` / `deliver` / `convert`)

| 命令 | 参数 | 说明 |
|---|---|---|
| `task create` | `<id> --author <a> [--job <jid>] [--purpose <p>] [--legacy-id <lid>]` | 创建简历定制任务 |
| `task open` | `<id>` | 只读查看任务状态、`needs_review` 与产物路径 |
| `task inputs` | `<id> [--from-task <tid>] [--revision <rev>] [--reuse layout\|draft]` | 一次拉取当前 JD、主资料、岗位备注与可选参照/复稿上下文 |
| `task save` | `<id> --spec <spec.json> --author <a>` | 保存结构化简历新版本（自动将资源去重入 `资产池/` 并绑定条目哈希） |
| `task import-artifact` | `<id> --html <file> --author <a> --purpose <p> [--sources <json>]` | 中段导入外部 HTML 产物 |
| `task versions` | `<id>` | 列出任务全部版本 |
| `task export-spec` | `<id> [--revision <rev>] [--refresh-materials]` | 导出结构化版本配置 |
| `task continue` | `<id> --author <a> [--revision <rev>] [--refresh-materials]` | 接续当前或历史来源任务并建立新版本 |
| `task configure` | `<id> --spec <spec.json>` | 更新任务元配置 |
| `convert` | `<id> --html <file> --author <a> [--sources <json>] [--chrome <path>]` | 无 JD 场景下的中间 HTML 转换渲染（不冒充正式简历） |
| `render html` | `<id> [--revision <rev>] [--chrome <path>]` | 生成字体子集化单页 HTML、真实分页探针、预览图与内容签名绑定 |
| `render pdf` | `<id> [--revision <rev>] [--chrome <path>] [--formal]` | 打印单页 A4 PDF 并校验文字与嵌入字体身份（`--formal` 要求先通过 `content-page` 独审） |
| `review record` | `<id> --revision <rev> --file <review.json>` | 登记独立审查结论（`content-page` 或 `pdf`，严禁作者自审） |
| `deliver` | `<id> [--revision <rev>]` | 校验双阶段独审与同作品签名绑定后登记正式交付物 |
| `binding` | `<id> [--revision <rev>] [--pdf]` | 计算并返回当前版本的内容签名绑定 |

要让中英文简历采用相同的标签列宽，在 `task save --spec` 使用的版本规格中设置 `"config": {"preset": "STANDARD", "label_layout": "shared"}`。已有页面预设和参数可保留，只需在 `config` 内添加 `label_layout`。渲染时项目标签列宽为 12 mm，技能标签列宽为 17 mm。省略该字段时沿用当前语言的默认布局。

---

## 7. 网申直填库 (`webcopy`)

| 命令 | 参数 | 说明 |
|---|---|---|
| `webcopy status` | `[--file <md>] [--source <name>]` | 只读比对源主资料与直填库，报告过期条目、字数超限与待补充项。默认库缺失时返回 `exists: false` 和 `next_step` |
| `webcopy show` | `[--entry <id>] [--max-chars <n>] [--file <md>]` | 按经历条目与字数预算直取字段与文案片段 |
| `webcopy sync` | `[--entries <ids...>] [--actor <a>] [--note <n>] [--file <md>] [--source <name>]` | 人工定稿后刷新同步基线（绝不自动覆盖手改成品） |
| `webcopy export-payload` | `[--file <md>] [--source <name>] [--output <json>]` | 按契约 D 导出机器友好的标准填表数据包 JSON（含 `fits: {"200","300","500"}`） |

同步基线按直填库路径与源主资料分别保存。条目对应关系以当前 `配置/profile.json` 中的映射为准。源主资料有未接收编辑时，`webcopy status` 和 `webcopy sync` 返回 `source_dirty: true`、`source_revision: null` 及 `source_base_revision`。`material checklist` 对应返回 `dirty`、`revision` 和 `base_revision`。

---

## 8. 历史业务记录只读兼容 (`record`) 与历史迁入 (`legacy`)

> 此版本不提供内置看板（`dashboard`）及所有申请进度写入命令（`record create/update/from-report`、`task progress`）。以下 `record` 命令仅提供对存量历史 `业务记录/` 的只读查询与核验。

| 命令 | 参数 | 说明 |
|---|---|---|
| `record list` | `[--kind <k>] [--summary] [--no-check-evidence] [--unlinked]` | 只读列出历史业务记录 |
| `record open` | `<id>` | 只读查看单条历史记录详情 |
| `legacy sources` | `[--id <legacy_id>]` | 查询已登记历史来源（优先走 `workspace.db`） |
| `legacy import` | `--spec <spec.json>` | 导入历史原件至 `来源/` |
| `legacy inspect` | `<source_root> [--registry <path>]` | 只读盘点待迁移旧工作区 |
| `legacy migrate` | `<id> --spec <spec.json>` | 按规格将旧工作区原地（`mode: "in-place"`）或拷贝迁入当前数据根 |
| `legacy query` | `<id> [--category <c>]` | 查询迁入清点明细 |

---

## 9. 备份与恢复 (`backup` / `checkpoint` / `restore`)

| 命令 | 参数 | 说明 |
|---|---|---|
| `backup` | `<destination>` | 创建完整数据根快照（自动排除 `.save.lock` 与 `索引/workspace.db*`） |
| `checkpoint` | `<destination>` | 创建轻量业务状态保存点（保留历史原件基线引用，自动排除 `索引/workspace.db*`） |
| `restore` | `<snapshot>` | 从完整快照或保存点恢复至目标数据根（恢复后可运行 `index rebuild` 重建索引） |
