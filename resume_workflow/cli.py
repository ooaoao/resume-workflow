import argparse
import json
import sys
from pathlib import Path
from . import __version__, version_info, storage as s, materials, jobs, legacy, tasks, render, delivery, recovery
from . import screening, migration, supplements, records, ingest, doctor, evidence, assets, webcopy, index_db
from . import workspace, merge, archive

def parser():
    p = argparse.ArgumentParser(description='独立简历工作流：明确资料根，接续已保存作品')
    p.add_argument('--data-root', type=Path, help='explicit root overrides workspace configuration')
    p.add_argument('--workspace', type=Path, help='workspace.json; defaults to the current system directory')
    commands = p.add_subparsers(dest='command', required=True)
    work = commands.add_parser('workspace').add_subparsers(dest='action', required=True)
    work.add_parser('init')
    work.add_parser('open').add_argument('--summary', action='store_true', help='输出精简工作区摘要')
    q = work.add_parser('doctor')
    q.add_argument('--fast', action='store_true', help='使用只读岗位索引并跳过深层文件巡检')
    q.add_argument('--suggest-links', action='store_true', help='include read-only candidate job_id matches for unlinked applications')
    q = work.add_parser('merge')
    q.add_argument('id')
    q.add_argument('--spec', type=Path, required=True)
    idx = commands.add_parser('index').add_subparsers(dest='action', required=True)
    q = idx.add_parser('rebuild')
    q.add_argument('--full', action='store_true', help='drop and recreate SQLite index tables from files')
    idx.add_parser('status')
    material = commands.add_parser('material').add_subparsers(dest='action', required=True)
    for name in ('init', 'read', 'update'):
        q = material.add_parser(name)
        q.add_argument('name', help='背景/兴趣/偏好 or 岗位/<id>/备注')
        if name != 'read':
            q.add_argument('--file', type=Path, required=True)
        if name == 'update':
            q.add_argument('--base-revision', required=True)
    q = material.add_parser('search')
    q.add_argument('query')
    q.add_argument('--names', nargs='*')
    q = material.add_parser('reindex')
    q.add_argument('--names', nargs='*')
    q = material.add_parser('entries')
    q.add_argument('name', nargs='?', default='背景', help='背景/兴趣/偏好 or 岗位/<id>/备注')
    q = material.add_parser('checklist')
    q.add_argument('--name', default='背景', help='source primary material name')
    q.add_argument('--output', type=Path, help='optional Markdown output path')
    old = commands.add_parser('legacy').add_subparsers(dest='action', required=True)
    q = old.add_parser('import')
    q.add_argument('--spec', type=Path, required=True, help='JSON list: path, id, role, optional review_scope')
    q = old.add_parser('inspect')
    q.add_argument('source_root', type=Path)
    q.add_argument('--registry', type=Path)
    q = old.add_parser('migrate')
    q.add_argument('id')
    q.add_argument('--spec', type=Path, required=True)
    q = old.add_parser('query')
    q.add_argument('id')
    q.add_argument('--category', choices=list(migration.ROOTS.values()))
    q = old.add_parser('sources')
    q.add_argument('--id', help='optional source legacy/migration identity')
    job = commands.add_parser('job').add_subparsers(dest='action', required=True)
    q = job.add_parser('import')
    q.add_argument('--id')
    q.add_argument('--jd', type=Path)
    q.add_argument('--metadata', type=Path)
    q.add_argument('--pool', type=Path)
    q = job.add_parser('open')
    q.add_argument('id')
    q = job.add_parser('select')
    q.add_argument('ids', nargs='+')
    q.add_argument('--mode', choices=['parallel', 'ordered'], default='parallel')
    q = job.add_parser('list')
    q.add_argument('--summary', action='store_true', help='return compact fields without legacy payloads or raw_response')
    q.add_argument('--company', help='filter by company substring (case-insensitive)')
    q.add_argument('--batch', help='filter by batch or job id substring (case-insensitive)')
    q.add_argument('--jd-status', choices=['全文', '部分', '摘要', 'UNKNOWN'])
    q.add_argument('--availability', choices=['active', 'closed', 'UNKNOWN'], help='filter by job availability')
    q.add_argument('--q', help='FTS5 full-text search query across company, title, locations, and JD text')
    q = job.add_parser('overview')
    q.add_argument('id')
    for name in ('update', 'policy'):
        q = job.add_parser(name)
        q.add_argument('id')
        q.add_argument('--spec', type=Path, required=True)
    q = job.add_parser('policy-open')
    q.add_argument('id')
    q = job.add_parser('ingest')
    q.add_argument('--source', type=Path, required=True)
    q.add_argument('--ids', type=Path)
    q.add_argument('--id-prefix', default='')
    q.add_argument('--actor', default='standardized-ingest')
    q.add_argument(
        '--jd-status', default=None, choices=['全文', '部分', '摘要', 'UNKNOWN'],
        help='fallback completeness when a job lacks per-job declaration; never silently overrides per-job evidence')
    task = commands.add_parser('task').add_subparsers(dest='action', required=True)
    q = task.add_parser('create')
    q.add_argument('id')
    q.add_argument('--job')
    q.add_argument('--author', required=True)
    q.add_argument('--legacy-id')
    q.add_argument('--purpose', choices=['resume', 'intermediate'], default='resume')
    q = task.add_parser('open')
    q.add_argument('id')
    q = task.add_parser('inputs')
    q.add_argument('id')
    q.add_argument('--from-task', help='source task for an explicitly selected historical revision')
    q.add_argument('--revision', help='explicit historical revision; omitted means current facts only')
    q.add_argument('--reuse', choices=['layout', 'draft'], default='layout',
                   help='layout returns configuration/resources only; draft also returns old content and basis')
    q = task.add_parser('save')
    q.add_argument('id')
    q.add_argument('--spec', type=Path, required=True)
    q.add_argument('--author', required=True)
    q = task.add_parser('import-artifact')
    q.add_argument('id')
    q.add_argument('--html', type=Path, required=True)
    q.add_argument('--author', required=True)
    q.add_argument('--purpose', choices=['resume', 'intermediate'], required=True)
    q.add_argument('--sources', type=Path, help='JSON list of accepted relative source files')
    q = task.add_parser('versions')
    q.add_argument('id')
    for name in ('export-spec', 'continue'):
        q = task.add_parser(name)
        q.add_argument('id')
        q.add_argument('--revision')
        q.add_argument('--refresh-materials', action='store_true')
        if name == 'continue':
            q.add_argument('--author', required=True)
    q = task.add_parser('configure')
    q.add_argument('id')
    q.add_argument('--spec', type=Path, required=True)
    q = commands.add_parser('convert')
    q.add_argument('id')
    q.add_argument('--html', type=Path, required=True)
    q.add_argument('--author', required=True)
    q.add_argument('--sources', type=Path)
    q.add_argument('--chrome')
    screen = commands.add_parser('screen').add_subparsers(dest='action', required=True)
    q = screen.add_parser('create')
    q.add_argument('id')
    q.add_argument('--jobs', type=Path, required=True, help='JSON array of current business job IDs')
    for name in ('record', 'compare'):
        q = screen.add_parser(name)
        q.add_argument('id')
        q.add_argument('--spec', type=Path, required=True)
    q = screen.add_parser('select')
    q.add_argument('id')
    q.add_argument('--jobs', type=Path, required=True)
    q.add_argument('--mode', choices=['parallel', 'ordered'], required=True)
    q.add_argument('--comparison')
    q.add_argument('--spec', type=Path, help='selection role, decision_text, dependencies')
    q = screen.add_parser('status')
    q.add_argument('id')
    q = screen.add_parser('brief')
    q.add_argument('id')
    q.add_argument('--materials', nargs='*', default=[])
    supplemental = commands.add_parser('supplement').add_subparsers(dest='action', required=True)
    for name in ('add', 'revise'):
        q = supplemental.add_parser(name)
        q.add_argument('id')
        q.add_argument('--spec', type=Path, required=True)
    for name in ('apply', 'show'):
        q = supplemental.add_parser(name)
        q.add_argument('id')
    record = commands.add_parser('record').add_subparsers(dest='action', required=True)
    q = record.add_parser('open')
    q.add_argument('id')
    q = record.add_parser('list')
    q.add_argument('--kind', choices=['activity', 'adoption', 'application', 'followup', 'legacy-record'])
    q.add_argument('--summary', action='store_true', help='omit raw evidence blobs and heavy nested payloads')
    q.add_argument('--no-check-evidence', action='store_true', help='skip evidence.changes() and mark review_checked=false')
    q.add_argument('--unlinked', action='store_true', help='only records missing job_id')
    rendering = commands.add_parser('render').add_subparsers(dest='action', required=True)
    for name in ('html', 'pdf'):
        q = rendering.add_parser(name)
        q.add_argument('id')
        q.add_argument('--revision')
        q.add_argument('--chrome')
        if name == 'pdf':
            q.add_argument('--formal', action='store_true')
    q = commands.add_parser('review').add_subparsers(dest='action', required=True).add_parser('record')
    q.add_argument('id')
    q.add_argument('--revision', required=True)
    q.add_argument('--file', type=Path, required=True)
    q = commands.add_parser('deliver')
    q.add_argument('id')
    q.add_argument('--revision')
    q = commands.add_parser('binding')
    q.add_argument('id')
    q.add_argument('--revision')
    q.add_argument('--pdf', action='store_true')
    q = commands.add_parser('backup')
    q.add_argument('destination', type=Path)
    q = commands.add_parser('checkpoint')
    q.add_argument('destination', type=Path)
    q = commands.add_parser('restore')
    q.add_argument('snapshot', type=Path)
    q = commands.add_parser('resume')
    q.add_argument('--resolve', help='retained partial save ID')
    q.add_argument('--keep-current', action='store_true', help='explicitly accept current files and abandon the incomplete transaction')
    commands.add_parser('status')
    commands.add_parser('version')
    q = commands.add_parser('platforms')
    q.add_argument('--name', help='optional platform key (e.g. moka, beisen, hotjob)')
    q = commands.add_parser('compact-evidence')
    q.add_argument('--apply', action='store_true', help='persist deduplicated sha256 digests; omitted means dry-run')
    q = commands.add_parser('compact-assets')
    q.add_argument('--apply', action='store_true', help='deduplicate unlocked revisions into 资产池/; omitted means dry-run')
    q = commands.add_parser('compact-archive', help='受控归档瘦身，默认只读盘点')
    mode = q.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='只读盘点（默认）')
    mode.add_argument('--apply', action='store_true', help='锁内提交已校验的瘦身事务')
    q.add_argument('--include-sources', action='store_true', help='同时扫描来源保存目录')
    wc = commands.add_parser('webcopy').add_subparsers(dest='action', required=True)
    q = wc.add_parser('status')
    q.add_argument('--file', type=Path, help='optional webcopy markdown path')
    q.add_argument('--source', default='背景', help='source primary material name')
    q = wc.add_parser('show')
    q.add_argument('--entry', help='entry ID (e.g. 3.1, 4.1, 10.1)')
    q.add_argument('--max-chars', type=int, help='filter snippets up to max character budget')
    q.add_argument('--file', type=Path, help='optional webcopy markdown path')
    q = wc.add_parser('sync')
    q.add_argument('--entries', nargs='*', help='optional specific source entry IDs to mark synced')
    q.add_argument('--actor', default='user')
    q.add_argument('--note', default='')
    q.add_argument('--file', type=Path, help='optional webcopy markdown path')
    q.add_argument('--source', default='背景', help='source primary material name')
    q = wc.add_parser('export-payload')
    q.add_argument('--file', type=Path, help='optional webcopy markdown path')
    q.add_argument('--source', default='背景', help='source primary material name')
    q.add_argument('--output', type=Path, help='optional JSON output path')
    return p

def _load_platforms(name=None):
    cfg = Path(__file__).resolve().parent / 'config' / 'platforms.json'
    data = json.loads(cfg.read_text(encoding='utf-8'))
    if name is not None:
        if name not in data:
            raise ValueError(f'unknown platform {name!r}; available: {", ".join(sorted(data))}')
        return {name: data[name]}
    return data


def _workspace_init(a):
    if a.data_root is None:
        raise ValueError('workspace init requires explicit --data-root')
    return workspace.configure(a.workspace, a.data_root)


def _legacy_sources(root, a):
    rows = legacy.source_records(root)
    return rows if a.id is None else [row for row in rows if row['legacy_id'] == a.id]


def _job_open(root, a):
    if '::' in a.id:
        from .source_workspaces import resolve
        source_root, local_id, _ = resolve(root, a.id)
        job = jobs.open_job(source_root, local_id)
        notes_rel = f'{jobs.job_dir_rel(source_root, local_id)}/备注.md'
        return {
            **job,
            'handle': a.id,
            'scope': 'historical',
            'files': {
                'jd': str(s.path(source_root, job['jd'])) if job['jd'] else None,
                'notes': str(s.path(source_root, notes_rel)),
            },
        }
    return jobs.open_job(root, a.id)


def _job_import(root, a):
    if a.pool:
        return jobs.import_pool(root, a.pool)
    if not a.id or not a.jd:
        raise ValueError('job import needs --pool or --id + --jd')
    return jobs.import_job(root, a.id, a.jd, s.read_json(a.metadata) if a.metadata else {})


def _task_continue(root, a):
    if '::' in a.id:
        from .source_workspaces import continue_task
        return continue_task(root, a.id, a.revision, a.author, a.refresh_materials)
    spec = tasks.export_spec(root, a.id, a.revision, a.refresh_materials)
    return tasks.save_revision(root, a.id, spec, a.author)


def _supplement_revise(root, a):
    spec = s.read_json(a.spec)
    return supplements.revise(root, a.id, spec['base_revision'], spec['proposed_text'])


def _resume_cmd(root, a):
    if a.resolve:
        if not a.keep_current:
            raise ValueError('--resolve requires --keep-current; inspect retained before/after/current first')
        return s.resolve_conflict(root, a.resolve, 'keep-current')
    if a.keep_current:
        raise ValueError('--keep-current requires --resolve <partial-save-id>')
    return s.resume(root)


def _status_cmd(root, _a):
    pending_transactions = []
    for name in ('.pending', '.preparing'):
        folder = s.path(root, name)
        if s.is_dir(folder):
            pending_transactions.extend(f'{name}/{p.name}' for p in sorted(s.iterdir(folder)))
    restoring = s.exists(s.path(root, '.restoring'))
    if restoring:
        pending_transactions.append('.restoring')
    if pending_transactions:
        return {
            'data_root': str(root),
            'status': 'needs_resume',
            'pending_transactions': pending_transactions,
            'next_step': (
                'repeat `restore` with its original checkpoint' if restoring else 'run `resume`'
            ),
        }
    issues = s.conflicts(root)
    app_index = records.applications_by_task(root)
    return {
        'data_root': str(root),
        'tasks': [
            tasks.open_task(root, f.parent.name, applications_index=app_index)
            for f in (root / '任务').glob('*/任务.json')
        ],
        'deliveries': [str(f.relative_to(root)) for f in (root / '交付').glob('*/*/登记.json')],
        'save_conflicts': issues,
        'pending_transactions': pending_transactions,
        'status': 'conflict' if issues else 'ready',
    }


def _webcopy_status(root, a):
    result = webcopy.status(root, webcopy_file=a.file, source_material=a.source,
                            allow_missing=a.file is None)
    if not result['exists']:
        result['next_step'] = (
            f'复制 examples/webcopy.example.md 到数据根下的 {webcopy.DEFAULT_WEBCOPY_REL}，'
            '按主资料替换示例内容后重新运行 `webcopy status`。'
        )
    return result


_PRE_ROOT_DISPATCH = {
    ('version', None): lambda a: version_info(),
    ('platforms', None): lambda a: _load_platforms(a.name),
    ('workspace', 'init'): _workspace_init,
}

_DISPATCH = {
    ('workspace', 'open'): lambda root, a: workspace.show(root, summary=a.summary),
    ('workspace', 'doctor'): lambda root, a: doctor.diagnose(root, suggest_links=a.suggest_links, fast=a.fast),
    ('workspace', 'merge'): lambda root, a: merge.import_saved(root, a.id, s.read_json(a.spec)),
    ('index', 'rebuild'): lambda root, a: index_db.rebuild(root, full=a.full),
    ('index', 'status'): lambda root, _a: index_db.index_status(root),
    ('material', 'init'): lambda root, a: materials.initialize(root, a.name, a.file.read_text(encoding='utf-8-sig')),
    ('material', 'read'): lambda root, a: materials.read_material(root, a.name),
    ('material', 'update'): lambda root, a: materials.write_material(
        root, a.name, a.base_revision, a.file.read_text(encoding='utf-8-sig')),
    ('material', 'search'): lambda root, a: materials.search(root, a.query, a.names),
    ('material', 'reindex'): lambda root, a: materials.reindex(root, a.names),
    ('material', 'entries'): lambda root, a: materials.list_entries(root, a.name),
    ('material', 'checklist'): lambda root, a: materials.export_application_checklist(root, name=a.name, output=a.output),
    ('legacy', 'import'): lambda root, a: legacy.import_legacy(root, s.read_json(a.spec)),
    ('legacy', 'inspect'): lambda _root, a: migration.inspect(a.source_root, a.registry),
    ('legacy', 'migrate'): lambda root, a: migration.import_workspace(root, a.id, s.read_json(a.spec)),
    ('legacy', 'query'): lambda root, a: migration.query(root, a.id, a.category),
    ('legacy', 'sources'): _legacy_sources,
    ('job', 'import'): _job_import,
    ('job', 'open'): _job_open,
    ('job', 'select'): lambda root, a: jobs.select(root, a.ids, a.mode),
    ('job', 'list'): lambda root, a: jobs.list_jobs(
        root,
        summary=a.summary,
        company=a.company,
        batch=a.batch,
        jd_status=a.jd_status,
        availability=a.availability,
        q=a.q,
    ),
    ('job', 'overview'): lambda root, a: jobs.overview(root, a.id),
    ('job', 'update'): lambda root, a: jobs.update(root, a.id, s.read_json(a.spec)),
    ('job', 'policy'): lambda root, a: jobs.policy(root, a.id, s.read_json(a.spec)),
    ('job', 'policy-open'): lambda root, a: s.read_json(s.path(root, f'岗位/共同条件/{jobs.business_id(a.id)}.json')),
    ('job', 'ingest'): lambda root, a: ingest.standardized(
        root, a.source, a.ids, a.id_prefix, a.actor, a.jd_status),
    ('task', 'create'): lambda root, a: tasks.create_task(root, a.id, a.job, a.author, a.purpose, a.legacy_id),
    ('task', 'open'): lambda root, a: tasks.open_task(root, a.id),
    ('task', 'inputs'): lambda root, a: tasks.inputs(root, a.id, a.revision, a.from_task, a.reuse),
    ('task', 'save'): lambda root, a: tasks.save_revision(root, a.id, s.read_json(a.spec), a.author),
    ('task', 'import-artifact'): lambda root, a: tasks.import_artifact(
        root, a.id, a.html, a.author, a.purpose, s.read_json(a.sources) if a.sources else []),
    ('task', 'versions'): lambda root, a: tasks.versions(root, a.id),
    ('task', 'export-spec'): lambda root, a: tasks.export_spec(root, a.id, a.revision, a.refresh_materials),
    ('task', 'continue'): _task_continue,
    ('task', 'configure'): lambda root, a: tasks.configure(root, a.id, s.read_json(a.spec)),
    ('convert', None): lambda root, a: tasks.convert_html(
        root, a.id, a.html, a.author, s.read_json(a.sources) if a.sources else [], a.chrome),
    ('screen', 'create'): lambda root, a: screening.create(root, a.id, s.read_json(a.jobs)),
    ('screen', 'record'): lambda root, a: screening.record(root, a.id, s.read_json(a.spec)),
    ('screen', 'compare'): lambda root, a: screening.compare(root, a.id, s.read_json(a.spec)),
    ('screen', 'select'): lambda root, a: screening.select(
        root, a.id, s.read_json(a.jobs), a.mode, a.comparison, s.read_json(a.spec) if a.spec else None),
    ('screen', 'status'): lambda root, a: screening.status(root, a.id),
    ('screen', 'brief'): lambda root, a: screening.brief(root, a.id, a.materials),
    ('supplement', 'add'): lambda root, a: supplements.add(root, a.id, s.read_json(a.spec)),
    ('supplement', 'revise'): _supplement_revise,
    ('supplement', 'apply'): lambda root, a: supplements.apply(root, a.id),
    ('supplement', 'show'): lambda root, a: supplements.show(root, a.id),
    ('record', 'open'): lambda root, a: records.show(root, a.id),
    ('record', 'list'): lambda root, a: records.list_records(
        root,
        kind=a.kind,
        summary=a.summary,
        check_evidence=not a.no_check_evidence,
        unlinked=a.unlinked,
    ),
    ('render', 'html'): lambda root, a: render.render_html(root, a.id, a.revision, a.chrome),
    ('render', 'pdf'): lambda root, a: render.render_pdf(root, a.id, a.revision, a.chrome, a.formal),
    ('review', 'record'): lambda root, a: delivery.record_review(root, a.id, a.revision, s.read_json(a.file)),
    ('deliver', None): lambda root, a: delivery.deliver(root, a.id, a.revision),
    ('binding', None): lambda root, a: render.binding(root, a.id, a.revision, a.pdf),
    ('backup', None): lambda root, a: recovery.backup(root, a.destination),
    ('checkpoint', None): lambda root, a: recovery.checkpoint(root, a.destination),
    ('restore', None): lambda root, a: recovery.restore(a.snapshot, root),
    ('resume', None): _resume_cmd,
    ('compact-evidence', None): lambda root, a: evidence.compact_workspace(root, dry_run=not a.apply),
    ('compact-assets', None): lambda root, a: assets.compact_workspace(root, dry_run=not a.apply),
    ('compact-archive', None): lambda root, a: archive.compact_archive(
        root, dry_run=not a.apply, include_sources=a.include_sources),
    ('webcopy', 'status'): _webcopy_status,
    ('webcopy', 'show'): lambda root, a: webcopy.show_snippets(
        root, webcopy_file=a.file, entry_id=a.entry, max_chars=a.max_chars),
    ('webcopy', 'sync'): lambda root, a: webcopy.sync_baseline(
        root,
        webcopy_file=a.file,
        source_material=a.source,
        entries=a.entries,
        actor=a.actor,
        note=a.note,
    ),
    ('webcopy', 'export-payload'): lambda root, a: webcopy.export_payload(
        root, webcopy_file=a.file, source_material=a.source, output=a.output),
    ('status', None): _status_cmd,
}


def execute(a):
    action = getattr(a, 'action', None)
    key = (a.command, action)
    if key in _PRE_ROOT_DISPATCH:
        return _PRE_ROOT_DISPATCH[key](a)
    handler = _DISPATCH.get(key)
    if handler is None:
        raise ValueError('unknown command')
    root = workspace.resolve(a.data_root, a.workspace)
    if key != ('workspace', 'doctor') and a.command not in ('restore', 'resume', 'status') and (
            s.exists(s.path(root, '.restoring'))):
        raise ValueError('unfinished checkpoint restore; repeat restore with its original checkpoint')
    return handler(root, a)

def main():
    a = parser().parse_args()
    try:
        result = execute(a)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if isinstance(result, dict) and result.get('status') == 'conflict':
            return 3
        if isinstance(result, dict) and result.get('check', {}).get('failures'):
            return 4
        return 0
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        error = {'error': str(exc), 'type': type(exc).__name__}
        if getattr(exc, '__notes__', None):
            error['notes'] = exc.__notes__
        print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
        return 2
