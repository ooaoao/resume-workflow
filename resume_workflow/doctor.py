"""Read-only workspace health diagnostics and candidate-link suggestions."""
import json
import os
from itertools import chain
from pathlib import Path
import re
import stat

from . import assets, index_db, jobs, profile_config, records, storage as s, tasks as task_mod, webcopy


def _norm(text):
    return re.sub(r'[\s\-_—–·()（）【】\[\],，.。:：/]+', '', str(text or '')).casefold()


def _company_aliases(text):
    raw = str(text or '').strip()
    normed = _norm(raw)
    for suffix in ('股份有限公司', '有限责任公司', '有限公司', '控股', '集团', '科技', '汽车'):
        if normed.endswith(suffix) and len(normed) > len(suffix) + 1:
            normed = normed[: -len(suffix)]
    return normed


def _suggest_job_candidates(unlinked_apps, jobs_catalog, max_suggestions=3):
    suggestions = []
    for app in unlinked_apps:
        comp = app.get('company') or ''
        title = app.get('job_title') or ''
        comp_n = _norm(comp)
        comp_short = _company_aliases(comp)
        title_n = _norm(title)
        scored = []
        for j in jobs_catalog:
            jc_n = _norm(j['company'])
            jc_short = _company_aliases(j['company'])
            jt_n = _norm(j['title'])
            reasons = []
            score = 0
            if comp_short and jc_short:
                if comp_n == jc_n:
                    score += 50
                    reasons.append('公司名完全匹配')
                elif comp_short == jc_short or comp_short in jc_short or jc_short in comp_short:
                    score += 35
                    reasons.append('公司名包含匹配')
            if title_n and jt_n:
                if title_n == jt_n:
                    score += 50
                    reasons.append('岗位名完全匹配')
                elif title_n in jt_n or jt_n in title_n:
                    score += 30
                    reasons.append('岗位名包含匹配')
                else:
                    # 最少连续 2 字双字重合辅助排序
                    bigrams_a = {title_n[i : i + 2] for i in range(max(0, len(title_n) - 1))}
                    bigrams_b = {jt_n[i : i + 2] for i in range(max(0, len(jt_n) - 1))}
                    overlap = len(bigrams_a & bigrams_b)
                    if overlap >= 2:
                        score += min(25, overlap * 5)
                        reasons.append(f'岗位名重合({overlap}词元)')
            if score >= 35:
                scored.append((score, j['id'], j['company'], j['title'], '；'.join(reasons)))
        scored.sort(key=lambda x: (-x[0], x[1]))
        candidates = [
            {'job_id': item[1], 'company': item[2], 'title': item[3], 'match_reason': item[4]}
            for item in scored[:max_suggestions]
        ]
        suggestions.append({
            'application_id': app['id'],
            'company': comp,
            'job_title': title,
            'state': app['state'],
            'candidates': candidates,
        })
    return suggestions


def _file_job_report(job_files, suggest_links):
    jd_counts = {'全文': 0, '部分': 0, '摘要': 0, 'UNKNOWN': 0}
    jobs_with_missing = []
    jobs_catalog = []
    for p in job_files:
        row = s.read_json(p)
        declared_status = row.get('jd_status') or 'UNKNOWN'
        status = jobs.effective_jd_status(row)
        jd_counts[status if status in jd_counts else 'UNKNOWN'] += 1
        mf = jobs.job_missing_fields(row)
        if mf or status != declared_status:
            detail = {'id': row['id'], 'jd_status': status, 'missing_fields': mf}
            if status != declared_status:
                detail['declared_jd_status'] = declared_status
            jobs_with_missing.append(detail)
        if suggest_links:
            jobs_catalog.append({
                'id': row['id'],
                **jobs.extract_job_summary_fields(row),
            })

    return {
        'total': sum(jd_counts.values()),
        'jd_status': jd_counts,
        'with_missing_fields': jobs_with_missing,
    }, jobs_catalog


def _disk_job_fingerprints(job_dir, invalid_paths):
    fingerprints = {}
    if job_dir is None:
        return fingerprints

    def directories(folder, relative):
        try:
            with os.scandir(s.io_path(folder)) as entries:
                for entry in entries:
                    child_rel = f'{relative}/{entry.name}'
                    try:
                        metadata = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        invalid_paths[child_rel] = str(exc)
                        continue
                    if s.is_linked(metadata):
                        invalid_paths[child_rel] = '禁止使用链接路径'
                    elif stat.S_ISDIR(metadata.st_mode):
                        yield entry.path, child_rel
        except FileNotFoundError:
            pass
        except OSError as exc:
            invalid_paths[relative] = str(exc)

    def collect(folder, relative):
        json_rel = f'{relative}/岗位.json'
        try:
            metadata = os.lstat(s.io_path(os.path.join(folder, '岗位.json')))
        except FileNotFoundError:
            return
        except OSError as exc:
            invalid_paths[json_rel] = str(exc)
            return
        if s.is_linked(metadata):
            invalid_paths[json_rel] = '禁止使用链接路径'
        elif stat.S_ISREG(metadata.st_mode):
            if metadata.st_nlink != 1:
                invalid_paths[json_rel] = '禁止使用硬链接文件'
            else:
                fingerprints[json_rel] = (metadata.st_mtime_ns, metadata.st_size)

    for folder, relative in directories(job_dir, '岗位'):
        collect(folder, relative)
        if relative == '岗位/批次':
            for batch, batch_rel in directories(folder, relative):
                for job, job_rel in directories(batch, batch_rel):
                    collect(job, job_rel)
    return fingerprints


def _indexed_job_report(root, index_state, fingerprints, suggest_links):
    source = 'index_unavailable'
    if not index_state.get('stale', True):
        snapshot = index_db.job_fast_snapshot(root)
        if snapshot is not None:
            indexed, counts = snapshot
            if indexed == fingerprints:
                catalog = (index_db.job_link_candidates(root) or []) if suggest_links else []
                return {'source': 'index', 'total': sum(counts.values()), 'jd_status': counts,
                        'with_missing_fields': None}, catalog
            source = 'index_mismatch'
    return {'source': source, 'total': None, 'jd_status': None, 'with_missing_fields': None,
            'hint': '请运行 index rebuild 重建岗位索引'}, []


def diagnose(root, *, suggest_links=False, max_suggestions=3, fast=False):
    """Run non-destructive health diagnostics across transactions, records, screening, tasks and jobs."""
    root = Path(root).absolute()
    invalid_paths = {}

    def checked(relative):
        try:
            return s.path(root, relative)
        except (OSError, ValueError) as exc:
            invalid_paths[Path(relative).as_posix()] = str(exc)
            return None

    def scan(folder, *parts):
        """Match one component at a time, validating each directory before descent."""
        if folder is None or not s.is_dir(folder):
            return
        head, *rest = parts
        children = sorted(s.iterdir(folder)) if head == '*' else [folder / head]
        for child in children:
            path = checked(child.relative_to(root))
            if path is None:
                continue
            if rest:
                yield from scan(path, *rest)
            elif s.exists(path):
                yield path

    def walk(folder):
        for path in scan(folder, '*'):
            yield path
            if s.is_dir(path):
                yield from walk(path)

    # 1. 事务与恢复状态
    pending_tx = [p.name for p in scan(checked('.pending'), '*')]
    preparing_tx = [p.name for p in scan(checked('.preparing'), '*')]
    restore_marker = checked('.restoring')
    restoring = restore_marker is not None and s.exists(restore_marker)
    save_conflicts = []
    for path in scan(checked('历史/保存冲突'), '*', 'result.json'):
        row = s.read_json(path)
        if row['state'] == 'partial-conflict':
            save_conflicts.append(row)
    index_paths = [checked(f'索引/workspace.db{suffix}') for suffix in ('', '-wal', '-shm', '-journal')]
    index_paths.append(checked(index_db.STALE_MARKER_REL))
    index_state = index_db.index_status(root) if all(index_paths) else {'error': 'invalid index path'}

    # 2. 业务记录扫描（统计冲突、缺报告、旧字段、未关联、旧内联 evidence）
    conflict_apps = []
    missing_report_apps = []
    legacy_status_apps = []
    unlinked_apps = []
    inline_ev_records = 0
    inline_ev_record_bytes = 0
    total_applications = 0

    for p in scan(checked('业务记录'), '*', '当前.json'):
        raw = s.read_bytes(p)
        has_inline = b'"value":' in raw or b'"value" :' in raw
        if has_inline and b'"evidence"' in raw:
            inline_ev_records += 1
            inline_ev_record_bytes += len(raw)
        if b'"application"' not in raw:
            continue
        row = json.loads(raw.decode('utf-8-sig'))
        if row.get('kind') != 'application':
            continue
        total_applications += 1
        for relative in records.application_report_paths(row):
            checked(relative)
        interp = records.interpret_application(row, root=root)
        data = row.get('data') or {}
        if interp['conflict']:
            conflict_apps.append({'id': row['id'], 'reason': interp['conflict_reason']})
        if not interp['retention'].get('report_files_ok', True):
            missing_report_apps.append({
                'id': row['id'],
                'missing_reports': interp['retention']['missing_reports'],
            })
        if interp['source_field'] in ('status', 'both', 'conflict'):
            legacy_status_apps.append(row['id'])
        if interp['links']['job_id'] is None:
            unlinked_apps.append({
                'id': row['id'],
                'company': data.get('company') or '',
                'job_title': data.get('job_title') or data.get('position') or '',
                'task_id': interp['links']['task_id'],
                'state': interp['state'],
            })

    # 3. 筛选案旧内联 evidence 扫描
    inline_ev_cases = []
    for p in scan(checked('筛选'), '*', '记录.json'):
        raw = s.read_bytes(p)
        if (b'"value":' in raw or b'"value" :' in raw) and b'"evidence"' in raw:
            inline_ev_cases.append({'case_id': p.parent.name, 'bytes': len(raw)})

    # 4. 任务目录杂文件 (.dmp / .browser-*) 与状态检查
    dmp_files = []
    browser_dirs = []
    unavailable_tasks = []
    needs_review_tasks = []
    # Task summaries and the asset audit also read descendants in these trees.
    # Validate their inputs before delegating.
    task_dir = checked('任务')
    if fast:
        checked('交付')
        checked('资产池')
    else:
        for p in walk(task_dir):
            if p.suffix.lower() == '.dmp' and s.is_file(p):
                dmp_files.append({'path': str(p.relative_to(root)), 'bytes': s.stat_path(p).st_size})
            elif p.name.startswith('.browser-') and s.is_dir(p):
                browser_dirs.append(str(p.relative_to(root)))
        for relative in ('交付', '资产池'):
            for _ in walk(checked(relative)):
                pass
    invalid_asset_paths = {
        Path(relative) for relative in invalid_paths
        if relative.split('/', 1)[0] in ('任务', '交付', '资产池')
    }
    blocked_task_ids = {
        Path(path.parts[1])
        for path in invalid_asset_paths
        if len(path.parts) >= 2 and path.parts[0] in ('任务', '交付')
    }
    for tf in scan(task_dir, '*', '任务.json'):
        tid = tf.parent.name
        if Path(tid) in blocked_task_ids or Path('交付') in invalid_asset_paths:
            unavailable_tasks.append({'id': tid, 'error': 'invalid path in task or delivery tree'})
            continue
        try:
            task = s.read_json(tf)
            if fast:
                if not isinstance(task, dict) or 'current_revision' not in task:
                    unavailable_tasks.append({'id': tid, 'error': 'invalid task manifest'})
                    continue
                revision = task['current_revision']
                if revision:
                    work = checked(f'{task_mod.revision_path(tid, revision)}/作品.json')
                    if work is None or not s.is_file(work):
                        unavailable_tasks.append({'id': tid, 'error': 'current revision unavailable'})
                continue
            if task['current_revision'] and task['job_id'] is not None:
                job_dir = jobs.job_dir_rel(root, task['job_id'])
                job_file = checked(f'{job_dir}/岗位.json')
                if job_file is None or not s.is_file(job_file):
                    unavailable_tasks.append({'id': tid, 'error': 'linked job file unavailable'})
                    continue
            opened = task_mod.open_task(root, tid, applications_index={})
            if opened.get('needs_review'):
                needs_review_tasks.append({'id': tid, 'needs_review': opened['needs_review']})
        except (OSError, ValueError) as exc:
            unavailable_tasks.append({'id': tid, 'error': str(exc)})

    # 5. 岗位池完整性扫描
    job_dir = checked('岗位')
    if fast:
        fingerprints = _disk_job_fingerprints(job_dir, invalid_paths)
        job_report, jobs_catalog = _indexed_job_report(root, index_state, fingerprints, suggest_links and unlinked_apps)
    else:
        job_files = chain(scan(job_dir, '*', '岗位.json'), scan(job_dir, '批次', '*', '*', '岗位.json'))
        job_report, jobs_catalog = _file_job_report(job_files, suggest_links)

    asset_report = assets.compact_workspace(root, dry_run=True) if not fast and not invalid_asset_paths else None

    result = {
        'data_root': str(root),
        'index': index_state,
        'transactions': {
            'pending': pending_tx,
            'preparing': preparing_tx,
            'restoring': restoring,
            'save_conflicts': [c.get('id') for c in save_conflicts],
        },
        'applications': {
            'total': total_applications,
            'conflicts': conflict_apps,
            'missing_reports': missing_report_apps,
            'legacy_status_count': len(legacy_status_apps),
            'unlinked_count': len(unlinked_apps),
            'unlinked_ids': [u['id'] for u in unlinked_apps],
        },
        'legacy_inline_evidence': {
            'record_files': inline_ev_records,
            'record_bytes': inline_ev_record_bytes,
            'screening_cases': inline_ev_cases,
            'screening_bytes': sum(c['bytes'] for c in inline_ev_cases),
            'hint': 'run `compact-evidence` (dry-run) / `compact-evidence --apply` to deduplicate',
        },
        'tasks': {
            'dmp_files': dmp_files,
            'dmp_bytes': sum(d['bytes'] for d in dmp_files),
            'browser_temp_dirs': browser_dirs,
            'unavailable': unavailable_tasks,
            'needs_review': needs_review_tasks,
        },
        'jobs': job_report,
    }
    if fast:
        result['mode'] = 'fast'
        result['assets'] = dict.fromkeys((
            'pool_files', 'pool_bytes', 'task_resource_bytes', 'task_duplicate_bytes',
            'delivery_resource_bytes', 'delivery_duplicate_bytes', 'html_bytes',
            'migratable_revisions', 'locked_revisions',
        ))
        result['assets']['skipped'] = True
        result['tasks']['skipped'] = ['dmp_files', 'browser_temp_dirs', 'needs_review']
    elif asset_report is None:
        result['assets'] = {'error': 'invalid path in task, delivery or asset tree'}
    else:
        result['assets'] = {
            'pool_files': asset_report['pool']['files'],
            'pool_bytes': asset_report['pool']['bytes'],
            'task_resource_bytes': asset_report['task_resources']['bytes'],
            'task_duplicate_bytes': asset_report['task_resources']['duplicate_bytes'],
            'delivery_resource_bytes': asset_report['delivery_resources']['bytes'],
            'delivery_duplicate_bytes': asset_report['delivery_resources']['duplicate_bytes'],
            'html_bytes': asset_report['html_files']['task_bytes'] + asset_report['html_files']['delivery_bytes'],
            'migratable_revisions': asset_report['migratable_revisions'],
            'locked_revisions': asset_report['locked_revisions'],
        }
    if fast or asset_report is not None:
        font_avail = assets.font_subset_capability()['available'] if fast else asset_report['font_subset']['available']
        result['assets'].update({
            'font_subset_available': font_avail,
            'font_subset_hint': (
                'fonttools>=4.50 available for WOFF2 font subsetting'
                if font_avail else 'install fonttools>=4.50 to enable WOFF2 font subsetting'
            ),
            'hint': (
                'run `compact-assets` (dry-run) / `compact-assets --apply` to deduplicate unlocked draft revisions into 资产池/'
                + ('' if font_avail else '; install fonttools>=4.50 for WOFF2 font subsetting')
            ),
        })

    wc_paths = [checked(webcopy.DEFAULT_WEBCOPY_REL), checked('主资料/背景.md')]
    wc_available = all(p is not None and s.is_file(p) for p in wc_paths)
    if wc_available:
        wc_paths.extend(checked(relative) for relative in (profile_config.PROFILE_REL, webcopy.SYNC_STATE_REL))
        head = checked('历史/主资料/背景/current.json')
        wc_paths.append(head)
        if head is not None and s.is_file(head):
            revision = s.read_json(head)['revision']
            wc_paths.append(checked(f'历史/主资料/背景/{revision}/内容.md'))
    if wc_available and all(wc_paths):
        wc_summary = webcopy.status_summary(root)
        if wc_summary:
            result['webcopy'] = wc_summary

    if suggest_links:
        result['link_suggestions'] = {
            'boundary': 'read-only suggestions for historical unlinked application records',
            'items': _suggest_job_candidates(unlinked_apps, jobs_catalog, max_suggestions=max_suggestions),
        }

    issue_count = (
        len(pending_tx)
        + len(preparing_tx)
        + (1 if restoring else 0)
        + len(save_conflicts)
        + len(conflict_apps)
        + len(missing_report_apps)
        + len(dmp_files)
        + len(browser_dirs)
        + len(unavailable_tasks)
        + len(invalid_paths)
        + int(fast and job_report['total'] is None)
    )
    result['invalid_paths'] = [{'path': path, 'error': error} for path, error in sorted(invalid_paths.items())]
    result['healthy'] = issue_count == 0
    result['issue_count'] = issue_count
    return result
