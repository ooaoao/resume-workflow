"""Read-only compatibility layer for historical activity, adoption, application and follow-up records."""
import json
from . import storage as s, evidence
from .jobs import business_id

APPLICATION_STATES = (
    'draft',
    'draft_saved',
    'submitted',
    'submission_confirmed_date_unknown',
)
RETENTION_STATES = ('confirmed', 'unconfirmed', 'pending_check', 'unknown')


def _path(identity):
    return f'业务记录/{business_id(identity)}/当前.json'


def _nonempty(value):
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else None
    return value


def _first_nonempty(data, *keys):
    for key in keys:
        if key in data:
            val = _nonempty(data.get(key))
            if val is not None:
                return val
    return None


def application_material_dir(identity):
    return f'网申材料/{business_id(identity)}'


def application_report_paths(row):
    """Extract all unique root-relative report paths declared on an application record."""
    data = row.get('data') or {}
    paths = []
    seen = set()
    primary = _first_nonempty(data, 'report_path', 'receipt_path')
    if isinstance(primary, str):
        seen.add(primary)
        paths.append(primary)
    extra = data.get('reports')
    if isinstance(extra, list):
        for item in extra:
            val = _nonempty(item)
            if isinstance(val, str) and val not in seen:
                seen.add(val)
                paths.append(val)
    return paths


def _check_report_files(root, report_paths):
    missing = []
    for rel in report_paths:
        try:
            target = s.path(root, rel)
            if not s.is_file(target):
                missing.append(rel)
        except ValueError:
            missing.append(rel)
    return missing


def _application_stages(data, category, state, body_retained, attachment_retained):
    filled = (
        state in APPLICATION_STATES
        or body_retained in (True, 'confirmed')
        or bool(data.get('completed'))
    )
    if state == 'draft_saved':
        draft_stage = '已独立暂存'
    elif state in ('submitted', 'submission_confirmed_date_unknown'):
        draft_stage = '未单独记录暂存'
    elif state == 'draft':
        draft_stage = '仅草稿未确认暂存'
    else:
        draft_stage = '未确认'

    if body_retained in (True, 'confirmed'):
        body_stage = '已回读确认'
    elif body_retained in (False, 'unconfirmed'):
        body_stage = '未留存'
    else:
        body_stage = '正文留存待核'

    if attachment_retained in (True, 'confirmed'):
        att_stage = '已回读确认'
    elif attachment_retained in (False, 'unconfirmed'):
        att_stage = '未留存'
    else:
        att_stage = '附件留存待核'

    if category == 'submitted_with_date':
        sub_stage = '已提交（有日期）'
    elif category == 'submitted_date_unknown':
        sub_stage = '已确认投递（日期未知）'
    elif category == 'conflict':
        sub_stage = '状态冲突待核'
    else:
        sub_stage = '未提交'

    return {
        'filled': '已填写' if filled else '未确认',
        'draft_saved': draft_stage,
        'body_readback': body_stage,
        'attachment_readback': att_stage,
        'submitted': sub_stage,
    }


def interpret_application(row, *, root=None):
    """Interpret canonical and legacy application fields into one unified read view."""
    data = row.get('data') or {}
    raw_state = _nonempty(data.get('state'))
    raw_status = _nonempty(data.get('status'))
    submitted_at = _nonempty(data.get('submitted_at'))

    links = {
        'job_id': _first_nonempty(data, 'job_id'),
        'task_id': _first_nonempty(data, 'task_id', 'resume_task_id'),
        'revision': _first_nonempty(data, 'revision', 'resume_revision'),
    }
    body_retained = _first_nonempty(data, 'body_retained', 'body_retained_after_reopen')
    attachment_retained = _first_nonempty(data, 'attachment_retained', 'attachment_retained_after_reopen')
    report_path = _first_nonempty(data, 'report_path', 'receipt_path')
    report_paths = application_report_paths(row)
    retention = {
        'body_retained': body_retained,
        'attachment_retained': attachment_retained,
        'report_path': report_path,
        'report_paths': report_paths,
    }
    if root is not None:
        missing = _check_report_files(root, report_paths)
        retention['missing_reports'] = missing
        retention['report_files_ok'] = len(missing) == 0

    base = {
        'id': row.get('id'),
        'actor': row.get('actor'),
        'recorded_at': row.get('recorded_at'),
        'submitted_at': submitted_at,
        'links': links,
        'retention': retention,
        'raw_fields': {'state': raw_state, 'status': raw_status},
    }

    def _finish(extra):
        return {
            **base,
            **extra,
            'stages': _application_stages(
                data, extra['category'], extra['state'], body_retained, attachment_retained),
        }

    if raw_state is not None and raw_status is not None and raw_state != raw_status:
        return _finish({
            'state': None,
            'source_field': 'conflict',
            'category': 'conflict',
            'submission_confirmed': False,
            'has_submitted_date': False,
            'conflict': True,
            'conflict_reason': f'conflicting data.state ({raw_state!r}) and legacy data.status ({raw_status!r})',
            'needs_clarification': True,
        })

    if raw_state is not None and raw_status is not None:
        resolved = raw_state
        source_field = 'both'
    elif raw_state is not None:
        resolved = raw_state
        source_field = 'state'
    elif raw_status is not None:
        resolved = raw_status
        source_field = 'status'
    else:
        resolved = None
        source_field = None

    if resolved == 'submitted':
        if submitted_at is not None:
            return _finish({
                'state': 'submitted',
                'source_field': source_field,
                'category': 'submitted_with_date',
                'submission_confirmed': True,
                'has_submitted_date': True,
                'conflict': False,
                'conflict_reason': None,
                'needs_clarification': False,
            })
        return _finish({
            'state': 'submitted',
            'source_field': source_field,
            'category': 'conflict',
            'submission_confirmed': False,
            'has_submitted_date': False,
            'conflict': True,
            'conflict_reason': 'submitted state missing actual submitted_at',
            'needs_clarification': True,
        })

    if resolved == 'submission_confirmed_date_unknown':
        if submitted_at is not None:
            return _finish({
                'state': 'submission_confirmed_date_unknown',
                'source_field': source_field,
                'category': 'conflict',
                'submission_confirmed': True,
                'has_submitted_date': True,
                'conflict': True,
                'conflict_reason': 'submission_confirmed_date_unknown conflicts with non-empty submitted_at',
                'needs_clarification': True,
            })
        return _finish({
            'state': 'submission_confirmed_date_unknown',
            'source_field': source_field,
            'category': 'submitted_date_unknown',
            'submission_confirmed': True,
            'has_submitted_date': False,
            'conflict': False,
            'conflict_reason': None,
            'needs_clarification': False,
        })

    # v0.1.0 used prepared before any website action was confirmed.
    if resolved in ('prepared', 'draft', 'draft_saved'):
        return _finish({
            'state': resolved,
            'source_field': source_field,
            'category': 'prepared' if resolved == 'prepared' else 'draft',
            'submission_confirmed': False,
            'has_submitted_date': False,
            'conflict': False,
            'conflict_reason': None,
            'needs_clarification': False,
        })

    return _finish({
        'state': resolved,
        'source_field': source_field,
        'category': 'unknown',
        'submission_confirmed': False,
        'has_submitted_date': False,
        'conflict': resolved is not None,
        'conflict_reason': (
            f'unsupported application state: {resolved!r}'
            if resolved is not None else 'missing application state'),
        'needs_clarification': True,
    })


def application_summary(row, *, root=None):
    return {
        'id': row.get('id'),
        'actor': row.get('actor'),
        'recorded_at': row.get('recorded_at'),
        'interpreted': interpret_application(row, root=root),
    }


def load_record(root, identity):
    return s.read_json(s.path(root, _path(identity)))


def show(root, identity):
    row = load_record(root, identity)
    if row.get('kind') == 'application':
        return {**row, 'interpreted': interpret_application(row, root=root)}
    return row


def _record_paths(root):
    folder = s.path(root, '业务记录')
    if s.is_dir(folder):
        for child in sorted(s.iterdir(folder)):
            relative = child.relative_to(folder.parent)
            if s.is_dir(s.path(root, relative)):
                path = s.path(root, relative / '当前.json')
                if s.is_file(path):
                    yield path


def applications_by_task(root):
    by_task = {}
    for p in _record_paths(root):
        raw = s.read_bytes(p)
        if b'"application"' not in raw:
            continue
        row = json.loads(raw.decode('utf-8-sig'))
        if row.get('kind') != 'application':
            continue
        summary = application_summary(row)
        task_id = summary['interpreted']['links']['task_id']
        if task_id:
            by_task.setdefault(task_id, []).append(summary)
    return by_task


def applications_for_task(root, task_id, explicit_ids=None, index=None):
    merged = {}
    for app_id in explicit_ids or ():
        row = load_record(root, app_id)
        if row.get('kind') != 'application':
            raise ValueError(f'record {app_id!r} is not an application record')
        merged[row['id']] = application_summary(row)
    scanned = index.get(task_id, []) if index is not None else applications_by_task(root).get(task_id, [])
    for summary in scanned:
        merged.setdefault(summary['id'], summary)
    return [merged[key] for key in sorted(merged)]


def job_records_bundle(root, job_id, task_ids=None):
    """Collect job-related applications, followups, task index and unlinked count in one pass."""
    task_id_set = set(task_ids or ())
    applications = []
    by_task = {}
    followups = []
    unlinked_count = 0
    relevant_markers = (b'"application"', b'"followup"', b'"adoption"', b'"activity"')
    for p in _record_paths(root):
        raw = s.read_bytes(p)
        if not any(marker in raw for marker in relevant_markers):
            continue
        row = json.loads(raw.decode('utf-8-sig'))
        kind = row.get('kind')
        if kind == 'application':
            info = interpret_application(row, root=root)
            links = info['links']
            if links['job_id'] is None:
                unlinked_count += 1
            if links['task_id']:
                by_task.setdefault(links['task_id'], []).append({
                    'id': row.get('id'),
                    'actor': row.get('actor'),
                    'recorded_at': row.get('recorded_at'),
                    'interpreted': info,
                })
            if links['job_id'] == job_id or (links['task_id'] and links['task_id'] in task_id_set):
                data = row.get('data') or {}
                applications.append({
                    'id': row.get('id'),
                    'actor': row.get('actor'),
                    'revision': row.get('revision'),
                    'recorded_at': row.get('recorded_at'),
                    'company': data.get('company'),
                    'job_title': data.get('job_title') or data.get('position'),
                    'platform': data.get('platform'),
                    'note': data.get('note'),
                    'interpreted': info,
                })
        elif kind in ('followup', 'adoption', 'activity'):
            data = row.get('data') or {}
            if data.get('job_id') == job_id or (data.get('task_id') and data['task_id'] in task_id_set):
                followups.append({
                    'id': row.get('id'),
                    'kind': kind,
                    'actor': row.get('actor'),
                    'recorded_at': row.get('recorded_at'),
                    'data': data,
                })
    followups.sort(key=lambda r: r.get('recorded_at') or '')
    return {
        'applications': applications,
        'applications_by_task': by_task,
        'followups': followups,
        'unlinked_applications_count': unlinked_count,
    }


def _summarize_record(root, row, *, check_evidence, needs_review):
    data = row.get('data') or {}
    base = {
        'id': row.get('id'),
        'kind': row.get('kind'),
        'actor': row.get('actor'),
        'revision': row.get('revision'),
        'recorded_at': row.get('recorded_at'),
        'review_checked': check_evidence,
        'needs_review': needs_review,
    }
    if row.get('kind') == 'application':
        base.update({
            'company': data.get('company'),
            'job_title': data.get('job_title') or data.get('position'),
            'platform': data.get('platform'),
            'interpreted': interpret_application(row, root=root),
        })
    else:
        short_keys = ('job_id', 'task_id', 'revision', 'company', 'job_title', 'position', 'note', 'state', 'status')
        base['data_summary'] = {k: data[k] for k in short_keys if k in data and data[k] is not None}
    return base


def list_records(root, *, kind=None, summary=False, check_evidence=True, unlinked=False):
    kind_marker = f'"{kind}"'.encode('utf-8') if kind else None
    cache = {}
    result = []
    for p in _record_paths(root):
        raw = s.read_bytes(p)
        if kind_marker is not None and kind_marker not in raw:
            continue
        try:
            row = json.loads(raw.decode('utf-8-sig'))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f'{p}: JSON/UTF-8: {exc}') from exc
        if kind is not None and row.get('kind') != kind:
            continue
        interpreted = interpret_application(row, root=root) if row.get('kind') == 'application' else None
        if unlinked:
            if interpreted is not None:
                if interpreted['links']['job_id'] is not None:
                    continue
            elif (row.get('data') or {}).get('job_id'):
                continue
        needs_review = evidence.changes(root, row.get('evidence', []), cache) if check_evidence else None
        if summary:
            result.append(_summarize_record(
                root, row, check_evidence=check_evidence, needs_review=needs_review))
            continue
        item = {**row, 'review_checked': check_evidence, 'needs_review': needs_review}
        if interpreted is not None:
            item['interpreted'] = interpreted
        result.append(item)
    return result
