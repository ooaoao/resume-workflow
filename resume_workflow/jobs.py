import json
import re
import sqlite3
from pathlib import Path
from . import index_db, legacy, storage as s

def business_id(value):
    value = str(value)
    if not value or value in ('.', '..') or any((c in value for c in '/\\:<>"|?*\x00')) or value.endswith((' ', '.')):
        raise ValueError('invalid business ID: ' + value)
    return value


def _safe_batch_name(batch) -> str:
    cleaned = re.sub(r'[/\\:<>"|?*\x00]+', '_', str(batch).strip()).strip(' .')
    return business_id(cleaned or '_')


def job_dir_rel(root, job_id) -> str:
    jid = business_id(job_id)
    flat = f'岗位/{jid}'
    if s.is_file(s.path(root, f'{flat}/岗位.json')):
        return flat
    hit = index_db.get_job_path(root, jid)
    if hit and s.is_file(s.path(root, hit['json_rel'])):
        return hit['rel_dir']
    batches_dir = s.path(root, '岗位/批次')
    if s.is_dir(batches_dir):
        for batch_dir in sorted(s.iterdir(batches_dir), key=lambda p: p.name):
            if not s.is_dir(batch_dir):
                continue
            candidate = f'岗位/批次/{batch_dir.name}/{jid}'
            if s.is_file(s.path(root, f'{candidate}/岗位.json')):
                return candidate
    return flat


def job_dir_for_write(root, job_id, *, batch=None) -> str:
    jid = business_id(job_id)
    existing = job_dir_rel(root, jid)
    if s.is_file(s.path(root, f'{existing}/岗位.json')):
        return existing
    if isinstance(batch, str) and batch.strip():
        return f'岗位/批次/{_safe_batch_name(batch)}/{jid}'
    return f'岗位/{jid}'


def _job_view(row):
    # First-package jobs did not record availability. Absence was never proof
    # that recruiting remained open.
    row.setdefault('availability', 'UNKNOWN')
    if row.get('jd_status') == '全文':
        row['jd_status'] = effective_jd_status(row)
    return row


def open_job(root, job_id):
    rel_dir = job_dir_rel(root, job_id)
    return _job_view(s.read_json(s.path(root, f'{rel_dir}/岗位.json')))


def job_missing_fields(job):
    """Return the current missing-field list, including historical updates."""
    legacy = job.get('legacy') or {}
    if 'last_update' in job and 'jd_missing_fields' in legacy:
        missing = legacy['jd_missing_fields']
    else:
        missing = job.get('missing_fields', legacy.get('jd_missing_fields'))
        if missing is None and job.get('missing_fields_json'):
            missing = json.loads(job['missing_fields_json'])
    if isinstance(missing, str) or (isinstance(missing, list) and all(isinstance(field, str) for field in missing)):
        return _normalize_missing_fields(missing)
    return missing or []


def effective_jd_status(job):
    """Treat a declared full JD with recorded gaps as partial."""
    status = job.get('jd_status') or 'UNKNOWN'
    legacy = job.get('legacy') or {}
    if status == '全文' and (job.get('missing_fields') or legacy.get('jd_missing_fields')
                            or job_missing_fields(job)):
        return '部分'
    return status


def _normalize_missing_fields(value):
    if value is None:
        return []
    fields = [value] if isinstance(value, str) else value
    if not isinstance(fields, list) or any(not isinstance(field, str) for field in fields):
        raise ValueError('jd_missing_fields must be a string or list of strings')
    return list(dict.fromkeys(field.strip() for field in fields if field.strip()))


def stage_import_job(root, job_id, jd_file, metadata, *, resume_existing=False,
                     source_identity=None, link_legacy_listing=False, local_jd=False,
                     batch=None):
    job_id = business_id(job_id)
    locations = metadata.get('locations')
    if locations is not None and not isinstance(locations, str):
        if not isinstance(locations, list) or any(not isinstance(item, str) for item in locations):
            raise ValueError('locations must be a string or list of strings')
    raw = Path(jd_file).read_bytes() if jd_file is not None else None
    if raw is None and metadata.get('jd_status') == '全文':
        raise ValueError('全文 JD requires the actual source text')
    try:
        text = raw.decode('utf-8-sig') if raw is not None else None
    except UnicodeError as exc:
        raise ValueError(f'{jd_file}: UTF-8 JD required') from exc
    if text is not None and not text.strip():
        raise ValueError('empty JD: ' + str(jd_file))
    base = job_dir_for_write(root, job_id, batch=batch)
    row = {'id': job_id, 'jd': f'{base}/JD_原始.md' if raw is not None else None, 'jd_status': metadata.get('jd_status', 'UNKNOWN'), 'eligibility': metadata.get('eligibility', 'UNKNOWN'), 'legacy': metadata, 'original': str(Path(jd_file).absolute()) if jd_file is not None else None}
    if 'jd_missing_fields' in metadata:
        row['missing_fields'] = _normalize_missing_fields(metadata['jd_missing_fields'])
    if local_jd and jd_file is not None:
        relative = Path(jd_file).absolute().relative_to(Path(root).absolute()).as_posix()
        s.path(root, relative)
        row['jd'] = relative
        row['jd_source'] = 'root-original'
    if source_identity is not None:
        member = source_identity['member']
        if member is None:
            if jd_file is not None:
                raise ValueError('source identity does not identify the supplied JD')
        elif ((not local_jd and not str(member).replace('\\', '/').startswith('来源/'))
              or s.path(root, member) != Path(jd_file).absolute()):
            raise ValueError('source identity must identify this accepted local archive member')
        row['source_identity'] = source_identity
    if s.is_file(s.path(root, f'{base}/岗位.json')):
        if resume_existing:
            existing = open_job(root, job_id)
            if source_identity is None:
                same_origin = existing['original'] == row['original']
            elif 'source_identity' in existing:
                same_origin = existing['source_identity'] == source_identity
            elif link_legacy_listing and source_identity['member'] is None:
                # Old listing-only jobs have no archived JD member to prove
                # origin. Require the caller's explicit association to this
                # migration, plus the retained pool and business identity.
                old_metadata = existing['legacy']
                same_origin = (
                    existing['jd'] is None
                    and existing['original'] is None
                    and jd_file is None
                    and old_metadata.get('pool_original') == source_identity['pool']
                    and job_id == str(old_metadata.get('batch')) + '--' + str(old_metadata.get('seq'))
                )
            else:
                # Earlier intake runs stored the received member only within an absolute
                # original path. Match the exact archived member from the
                # migration's retained mapping, including its intake UUID.
                # Do not guess by filename or discard the old trace location.
                origin = Path(existing['original']).parts if existing['original'] else ()
                relative = Path(source_identity['member']).parts if source_identity['member'] else ()
                same_origin = bool(relative) and tuple(part.casefold() for part in origin[-len(relative):]) == tuple(part.casefold() for part in relative)
            same_source = same_origin and existing['legacy'] == metadata
            accepted = s.path(root, existing['jd']).read_bytes() if existing['jd'] is not None else None
            if same_source and accepted == raw:
                # A completed earlier item is reused; never rewrite notes,
                # qualification decisions or other current user state.
                return existing, base, text, {}, True
            raise ValueError('existing batch job identity/content conflict: ' + job_id)
        raise FileExistsError(job_id)
    changes = {f'{base}/岗位.json': s.json_bytes(row)}
    if raw is not None and not local_jd:
        changes[row['jd']] = raw
    return row, base, text, changes, False


def commit_job_units(root, units, *, max_files=100, max_bytes=32 * 1024 * 1024):
    """Caller holds lock. Commit per-job file groups atomically so a job is never split across chunks."""
    chunks = 0
    total_files = 0
    total_bytes = 0
    batch = {}
    batch_bytes = 0
    for unit in units:
        if not unit:
            continue
        unit_bytes = sum(len(v) for v in unit.values())
        if batch and (len(batch) + len(unit) > max_files or batch_bytes + unit_bytes > max_bytes):
            s.commit_chunked(root, batch, chunk_size=len(batch), max_bytes=max(batch_bytes, 1))
            chunks += 1
            batch = {}
            batch_bytes = 0
        batch.update(unit)
        batch_bytes += unit_bytes
        total_files += len(unit)
        total_bytes += unit_bytes
    if batch:
        s.commit_chunked(root, batch, chunk_size=len(batch), max_bytes=max(batch_bytes, 1))
        chunks += 1
    return {'chunks': chunks, 'files': total_files, 'bytes': total_bytes}


def _index_sync_warning(exc):
    return f'业务文件已保存，索引同步失败（{type(exc).__name__}）。可稍后运行 `index rebuild`。'


def _sync_job_index(root, sync, *args, **kwargs):
    try:
        if s.is_file(index_db.db_path(root)):
            sync(root, *args, **kwargs)
    except (sqlite3.Error, OSError) as exc:
        return _index_sync_warning(exc)
    return None


def import_job(root, job_id, jd_file, metadata, *, resume_existing=False,
               source_identity=None, link_legacy_listing=False, local_jd=False,
               batch=None):
    with s.lock(root):
        row, base, text, changes, existed = stage_import_job(
            root, job_id, jd_file, metadata,
            resume_existing=resume_existing,
            source_identity=source_identity,
            link_legacy_listing=link_legacy_listing,
            local_jd=local_jd,
            batch=batch,
        )
        if not existed:
            s.commit(root, changes)
        warning = _sync_job_index(root, index_db.upsert_job, row, rel_dir=base,
                                  json_rel=f'{base}/岗位.json', jd_text=text)
        if warning:
            row = {**row, 'index_sync_warning': warning}
    return row


def import_pool(root, pool_file):
    p = Path(pool_file).absolute()
    pool = s.read_json(p)
    positions = pool.get('positions')
    if not isinstance(positions, list):
        raise ValueError(f'{p}: positions list required')
    batch_name = str(pool.get('batch') or p.parent.name).strip() or p.parent.name
    rows = []
    job_units = []
    batch_items = []
    seen_in_batch = {}
    warning = None
    with s.lock(root):
        for position in positions:
            jd = position.get('jd_file')
            if not jd and position.get('jd_status') == '全文':
                raise ValueError(f"{p}: seq={position.get('seq')}: jd_file missing")
            jdp = s.path(p.parent, jd) if jd else None
            if jdp is not None and not jdp.exists() and position.get('jd_status') != '全文':
                jdp = None
            ident = f"{pool.get('batch', p.parent.name)}--{position['seq']}"
            metadata = {
                **position,
                'batch': pool.get('batch', p.parent.name),
                'pool_file': str(p),
                'simulation_only': pool.get('simulation_only', False),
            }
            row, base, text, job_changes, existed = stage_import_job(
                root, ident, jdp, metadata, resume_existing=True, batch=batch_name,
            )
            if ident in seen_in_batch:
                if seen_in_batch[ident] != job_changes:
                    raise ValueError('duplicate batch job identity/content conflict: ' + ident)
                rows.append(row)
                continue
            seen_in_batch[ident] = job_changes
            if not existed:
                job_units.append(job_changes)
            batch_items.append({
                'job_row': row,
                'rel_dir': base,
                'json_rel': f'{base}/岗位.json',
                'jd_text': text,
            })
            rows.append(row)
        if job_units:
            commit_job_units(root, job_units)
        if batch_items:
            warning = _sync_job_index(root, index_db.upsert_jobs_batch, batch_items)
    # A retry must see the saved relations even if the last index sync failed.
    with index_db.defer_source_index(root):
        sources = legacy.import_legacy(root, [{
            'path': str(p.parent), 'id': pool.get('batch', p.parent.name), 'role': 'job-batch-originals',
        }], reuse_existing=True)
    if sources:
        source_warning = _sync_job_index(root, index_db.upsert_legacy_sources_batch, sources)
        warning = warning or source_warning
    if warning:
        return [{**row, 'index_sync_warning': warning} for row in rows]
    return rows

def select(root, ids, mode='parallel'):
    if mode not in ('parallel', 'ordered'):
        raise ValueError('selection mode: parallel/ordered')
    if len(set(ids)) != len(ids):
        raise ValueError('duplicate selected job')
    for j in ids:
        open_job(root, j)
    row = {'mode': mode, 'jobs': ids, 'meaning': 'user selection; eligibility/open status unchanged'}
    with s.lock(root):
        s.commit(root, {'岗位/选择.json': s.json_bytes(row)})
    return row

def selection(root):
    return s.read_json(s.path(root, '岗位/选择.json'))


def _location_parts(value):
    if isinstance(value, dict):
        for key in sorted(value, key=str):
            yield from _location_parts(value[key])
    elif isinstance(value, list):
        for item in value:
            yield from _location_parts(item)
    elif value is not None:
        text = str(value).strip()
        if text:
            yield text


def _normalize_locations(value):
    if isinstance(value, (dict, list)):
        return list(_location_parts(value))
    return next(_location_parts(value), None)


def _first_text(*values):
    return next((value.strip() for value in values if isinstance(value, str) and value.strip()), None)


def extract_job_summary_fields(job):
    """Resolve canonical summary fields and their historical aliases."""
    legacy = job.get('legacy')
    if not isinstance(legacy, dict):
        legacy = {}
    locations = None
    for value in (job.get('locations'), legacy.get('locations'), legacy.get('city'),
                  legacy.get('location'), legacy.get('工作地点')):
        locations = _normalize_locations(value)
        if locations is not None:
            break
    return {
        'company': _first_text(job.get('company'), legacy.get('company'), legacy.get('recruitment_entity'),
                               legacy.get('employer'), legacy.get('公司')),
        'title': _first_text(job.get('title'), job.get('job_title'), legacy.get('job_title'),
                             legacy.get('title'), legacy.get('position'), legacy.get('job'),
                             legacy.get('岗位名称')),
        'locations': locations,
    }


def _summarize_job(row):
    legacy_meta = row.get('legacy') or {}
    return {
        'id': row['id'],
        **extract_job_summary_fields(row),
        'jd_status': effective_jd_status(row),
        'missing_fields': job_missing_fields(row),
        'availability': row.get('availability') or 'UNKNOWN',
        'eligibility': row.get('eligibility') or 'UNKNOWN',
        'cohort': row.get('cohort') or legacy_meta.get('cohort') or legacy_meta.get('cohort_year'),
        'batch_status': row.get('batch_status') or legacy_meta.get('batch_status') or legacy_meta.get('campaign_status'),
        'jd': row.get('jd', row.get('jd_rel')),
    }


def list_jobs(root, *, summary=False, company=None, batch=None, jd_status=None,
              availability=None, q=None):
    rows = index_db.query_jobs(
        root,
        company=company,
        batch=batch,
        jd_status=jd_status,
        availability=availability,
        q=q,
    )
    if summary:
        return [_summarize_job(row) for row in rows]
    return [_job_view(s.read_json(s.path(root, row['json_rel']))) for row in rows]


def overview(root, job_id):
    """Read-only full-lifecycle summary for one job across pool, screening, tasks and applications."""
    from . import materials, records, screening as screen_mod, tasks as task_mod
    job = open_job(root, job_id)
    jd_rel = job.get('jd')
    jd_abs = str(s.path(root, jd_rel)) if jd_rel else None
    jd_exists = bool(jd_rel and s.is_file(s.path(root, jd_rel)))
    note_name = f'岗位/{business_id(job_id)}/备注'
    notes_file = s.path(root, materials.rel(note_name, root=root))
    notes_text = materials.peek_material(root, note_name, missing_ok=True)['text']
    job_block = {
        'id': job['id'],
        **extract_job_summary_fields(job),
        'jd_status': effective_jd_status(job),
        'missing_fields': job_missing_fields(job),
        'availability': job.get('availability', 'UNKNOWN'),
        'eligibility': job.get('eligibility', 'UNKNOWN'),
        'jd_path': jd_abs,
        'jd_exists': jd_exists,
        'notes_path': str(notes_file) if notes_file.is_file() else None,
        'has_custom_notes': bool(notes_text.strip() and notes_text.strip() != '# Notes'),
    }

    global_selected = False
    sel_file = s.path(root, '岗位/选择.json')
    if sel_file.is_file():
        global_selected = job_id in (s.read_json(sel_file).get('jobs') or [])

    screening_cases = []
    ev_cache = {}
    screen_dir = s.path(root, '筛选')
    if screen_dir.is_dir():
        for rec in sorted(screen_dir.glob('*/记录.json')):
            try:
                base = s.read_json(s.path(root, rec.relative_to(root)))
            except (OSError, ValueError):
                continue
            scoped_jobs = base.get('jobs') if isinstance(base, dict) else None
            if not isinstance(scoped_jobs, list) or job_id not in scoped_jobs:
                continue
            case = screen_mod.load(root, rec.parent.name, base=base)
            evaluated = screen_mod.evaluate_case_reviews(
                root, case, job_ids=[job_id], cache=ev_cache,
            )
            stage_summaries = {}
            for (jid, stage), event in evaluated['latest_events'].items():
                if jid != job_id:
                    continue
                stage_summaries[stage] = {
                    'id': event['id'],
                    'basis': event.get('basis'),
                    'current_applicability': event.get('current_applicability'),
                    'gate': event.get('gate'),
                    'coverage': event.get('coverage'),
                    'logic_result': event.get('logic_result'),
                    'judgment': event.get('judgment'),
                    'needs_review': evaluated['event_reasons'].get(event['id'], []),
                }
            comparisons = []
            for comp in evaluated['comparisons']:
                group_hits = [g for g, members in (comp.get('groups') or {}).items() if job_id in members]
                relevant_ev = [
                    eid for eid in comp.get('assessment_ids', [])
                    if eid in evaluated['event_reasons']
                ]
                if group_hits or relevant_ev:
                    comparisons.append({
                        'id': comp['id'],
                        'groups': group_hits,
                        'reason': comp.get('reason'),
                        'needs_review': comp['needs_review'],
                    })
            selections = [
                {
                    'id': sel['id'],
                    'role': sel.get('role'),
                    'mode': sel.get('mode'),
                    'decision_text': sel.get('decision_text'),
                    'quota_checks': sel.get('quota_checks', []),
                    'needs_review': sel['needs_review'],
                }
                for sel in evaluated['selections']
            ]
            screening_cases.append({
                'case_id': case.get('id', rec.parent.name),
                'latest_stages': stage_summaries,
                'comparisons': comparisons,
                'selections': selections,
            })

    matching_task_ids = []
    task_dir = s.path(root, '任务')
    if task_dir.is_dir():
        for tf in sorted(task_dir.glob('*/任务.json')):
            tdata = s.read_json(tf)
            if tdata.get('job_id') == job_id:
                matching_task_ids.append(tdata['id'])

    rec_bundle = records.job_records_bundle(root, job_id, task_ids=matching_task_ids)
    app_index = rec_bundle['applications_by_task']
    job_tasks = []
    for tid in matching_task_ids:
        opened = task_mod.open_task(root, tid, applications_index=app_index)
        job_tasks.append({
            'id': opened['id'],
            'purpose': opened.get('purpose'),
            'adoption': opened.get('adoption'),
            'submission': opened.get('submission'),
            'current_revision': opened.get('current_revision'),
            'needs_review': opened.get('needs_review', []),
            'needs_review_details': opened.get('needs_review_details', []),
            'current_work_summary': opened.get('current_work_summary'),
            'delivered_revisions': opened.get('delivered_revisions', []),
            'progress': opened.get('progress', []),
            'legacy_unlinked_submission': opened.get('legacy_unlinked_submission', False),
        })

    applications = rec_bundle['applications']
    followups = rec_bundle['followups']
    latest_followup = followups[-1] if followups else None
    unlinked_count = rec_bundle['unlinked_applications_count']

    selected_in_case = any(bool(c['selections']) for c in screening_cases)
    is_selected = global_selected or selected_in_case
    next_actions = []
    if is_selected and not job_tasks:
        if job_block['jd_status'] == '全文':
            next_actions.append('岗位已选但尚未建立制稿任务，可运行 `task create` 开始定制简历。')
        else:
            next_actions.append(f"岗位已选但当前 JD 为 {job_block['jd_status']}（非全文），需补全 JD 后方可正式制稿。")
    for t in job_tasks:
        cur_sum = t.get('current_work_summary')
        del_revs = {d['revision'] for d in t.get('delivered_revisions', [])}
        if t.get('needs_review'):
            next_actions.append(f"任务 {t['id']} 的依据发生变化（{t['needs_review']}），请核对变更影响并决定是否新建修订版。")
        if cur_sum and del_revs and t['current_revision'] not in del_revs:
            next_actions.append(f"任务 {t['id']} 旧版已交付，但当前新版 {t['current_revision']} 尚未正式交付，需完成渲染与双阶段独审。")
        elif cur_sum and not del_revs:
            next_actions.append(f"任务 {t['id']} 当前版 {t['current_revision']} 尚未交付登记，可继续渲染或记录独审。")
    for app in applications:
        interp = app['interpreted']
        stages = interp['stages']
        if interp['conflict']:
            next_actions.append(f"申请记录 {app['id']} 存在状态冲突（{interp['conflict_reason']}），请核对并更新。")
        elif stages['attachment_readback'] == '附件留存待核':
            next_actions.append(f"申请记录 {app['id']} 当前状态为“{stages['draft_saved']} / 正文{stages['body_readback']}”，附件留存待核，建议重开页面核验后更新记录。")
        if not interp['retention']['report_files_ok']:
            next_actions.append(f"申请记录 {app['id']} 缺少本地网申报告：{interp['retention']['missing_reports']}。")
    if unlinked_count > 0 and not applications:
        next_actions.append(f"当前共有 {unlinked_count} 条历史申请尚未关联 job_id，可运行 `record list --kind application --unlinked --summary` 排查补挂。")
    if not next_actions and not screening_cases and not job_tasks and not applications:
        next_actions.append('可先将该岗纳入筛选案，完成资格与匹配评估。')

    return {
        'job': job_block,
        'selected': is_selected,
        'screening': screening_cases,
        'tasks': job_tasks,
        'applications': applications,
        'followups': followups,
        'latest_followup': latest_followup,
        'unlinked_applications_count': unlinked_count,
        'next_actions': next_actions,
    }


def update(root, job_id, spec):
    with s.lock(root):
        base = job_dir_rel(root, job_id)
        old = s.read_json(s.path(root, f'{base}/岗位.json'))
        old.setdefault('availability', 'UNKNOWN')
        expected = spec['base']
        if isinstance(expected, dict) and 'index_sync_warning' in expected and 'index_sync_warning' not in old:
            expected = {key: value for key, value in expected.items() if key != 'index_sync_warning'}
        if expected != _job_view(old.copy()) and expected != old:
            raise s.Conflict('job changed since open: ' + job_id)
        if not spec.get('actor'):
            raise ValueError('source/actor required for job update')
        before = s.path(root, old['jd']).read_bytes() if old['jd'] is not None else None
        changes = {}
        history = base + '/历史/' + s.uid()
        changes[history + '/岗位.json'] = s.json_bytes(old)
        if before is not None:
            changes[history + '/JD.md'] = before
        metadata = spec.get('metadata', {})
        row = {**old, 'legacy': {**old['legacy'], **metadata}}
        if 'jd_missing_fields' in metadata:
            row['missing_fields'] = _normalize_missing_fields(metadata['jd_missing_fields'])
        if 'jd_status' in metadata:
            row['jd_status'] = metadata['jd_status']
        if 'jd_status' in spec:
            if 'jd_status' in metadata and spec['jd_status'] != metadata['jd_status']:
                raise ValueError('conflicting JD completeness declarations')
            row['jd_status'] = spec['jd_status']
        row['legacy']['jd_status'] = row['jd_status']
        if 'availability' in spec:
            if spec['availability'] not in ('active', 'closed', 'UNKNOWN'):
                raise ValueError('availability: active/closed/UNKNOWN')
            row['availability'] = spec['availability']
        if 'jd_text' in spec:
            prior_text = before.decode('utf-8-sig').replace('\r\n', '\n') if before is not None else None
            if prior_text != spec['base_jd']:
                raise s.Conflict('JD changed since open')
            if not spec['jd_text'].strip():
                raise ValueError('empty updated JD')
            row['jd'] = base + '/JD_原始.md' if old.get('jd_source') == 'root-original' else old['jd'] or base + '/JD_原始.md'
            row.pop('jd_source', None)
            changes[row['jd']] = spec['jd_text'].encode('utf8')
        if row['jd_status'] == '全文' and row['jd'] is None:
            raise ValueError('全文 JD requires actual source text')
        row['last_update'] = {'actor': spec['actor'], 'reason': spec.get('reason'), 'source': spec.get('source')}
        changes[base + '/岗位.json'] = s.json_bytes(row)
        s.commit(root, changes, {old['jd']: before} if old['jd'] is not None else None)
        warning = _sync_job_index(root, index_db.upsert_job, row, rel_dir=base, json_rel=f'{base}/岗位.json')
        if warning:
            row = {**row, 'index_sync_warning': warning}
        return _job_view(row)


def policy(root, identity, spec):
    from . import evidence
    relative = f'岗位/共同条件/{business_id(identity)}.json'
    with s.lock(root):
        for job_id in spec['jobs']:
            open_job(root, job_id)
        current = s.read_json(s.path(root, relative)) if s.path(root, relative).exists() else None
        if current is not None and spec.get('base_revision') != current['revision']:
            raise s.Conflict('policy revision conflict')
        if not spec.get('text') or not spec.get('sources'):
            raise ValueError('policy requires actual text, explicit scope and sources')
        if any(ref['kind'] not in ('source', 'job') for ref in spec['sources']):
            raise ValueError('official policy must cite original source/JD, not recursively cite policies')
        row = {'id': identity, 'revision': s.uid(), 'content': {
            'jobs': spec['jobs'], 'text': spec['text'], 'constraints': spec.get('constraints', []),
            'evidence': evidence.capture(root, spec['sources']),
        }}
        changes = {relative: s.json_bytes(row)}
        if current is not None:
            changes[f'岗位/共同条件/历史/{identity}/{current["revision"]}.json'] = s.json_bytes(current)
        s.commit(root, changes)
        return row
