"""Reviews assert externally supplied identities; never manufacture a reviewer."""
import sqlite3
from pathlib import Path
from . import storage as s, tasks, render, assets, index_db, profile_config, recovery


def _require_technical_checks(root, folder, *, pdf=False):
    failures = list(s.read_json(s.path(folder, 'html_check.json'))['failures'])
    if pdf:
        failures.extend(s.read_json(s.path(folder, 'pdf_check.json'))['failures'])
    if not failures:
        require_photo = profile_config.load_profile(root)['render']['require_photo']
        dom = s.read_json(s.path(folder, 'html_dom.json'))
        failures.extend(render.html_evidence_failures(folder, dom, require_photo=require_photo))
    if failures:
        raise ValueError('technical checks failed: ' + ', '.join(failures))

def record_review(root, task_id, revision, review):
    from .source_workspaces import require_current
    require_current(task_id)
    with s.lock(root):
        folder, work = tasks.get_revision(root, task_id, revision)
        kind = review['kind']
        if kind not in ('content-page', 'pdf'):
            raise ValueError('review kind: content-page/pdf')
        if not review.get('reviewer') or review['reviewer'] == work['author']:
            raise ValueError('independent reviewer identity required; author cannot self-review')
        if review['status'] not in ('accepted', 'rejected'):
            raise ValueError('review status: accepted/rejected')
        if not isinstance(review.get('findings'), list):
            raise ValueError('review findings list required')
        if review['status'] == 'accepted' and any((f.get('status') != 'resolved' for f in review['findings'])):
            raise ValueError('unresolved review findings')
        current = render.binding(root, task_id, revision, pdf=kind == 'pdf')
        if review['binding'] != current:
            raise ValueError('review binding does not match current work')
        if review['status'] == 'accepted':
            _require_technical_checks(root, folder, pdf=kind == 'pdf')
        if kind == 'pdf':
            require_review(root, task_id, revision, 'content-page', render.binding(root, task_id, revision))
        report = Path(review['report_file']).read_bytes()
        if not report.strip():
            raise ValueError('actual independent report is empty')
        ident = s.uid()
        row = {k: v for k, v in review.items() if k != 'report_file'}
        row['report'] = f'审查/{kind}-{ident}.md'
        row['report_digest'] = render.digest(report)
        row['identity_basis'] = 'caller-supplied external reviewer ID; controller verifies actual independence'
        base = str(folder.relative_to(Path(root))).replace('\\', '/')
        s.commit(root, {f"{base}/{row['report']}": report, f'{base}/审查/{kind}.json': s.json_bytes(row)})
        return row

def require_review(root, task_id, revision, kind, current):
    folder, _ = tasks.get_revision(root, task_id, revision)
    p = folder / '审查' / (kind + '.json')
    if not p.exists():
        raise ValueError('independent ' + kind + ' review required')
    row = s.read_json(p)
    if row['binding'] != current or row['status'] != 'accepted':
        raise ValueError('review binding changed or review not accepted: ' + kind)
    if render.digest(s.path(folder, row['report']).read_bytes()) != row['report_digest']:
        raise ValueError('review report changed: ' + kind)
    return row

_DELIVERABLE_TOP_FILES = frozenset((
    'compaction_audit.json',
    'html_binding.json',
    'pdf_binding.json',
    'pdf_text.txt',
    'html_stage.log',
    'pdf_stage.log',
))


def _deliverable_files(folder, bound_files):
    selected = []
    for f in sorted(folder.rglob('*')):
        if not f.is_file():
            continue
        relative = str(f.relative_to(folder)).replace('\\', '/')
        parts = relative.split('/')
        name = parts[-1]
        lower_name = name.lower()
        if lower_name.endswith(('.dmp', '.tmp')) or any(part.startswith('.') for part in parts) or 'Crashpad' in parts:
            continue
        if relative in bound_files or relative in _DELIVERABLE_TOP_FILES or parts[0] == '审查':
            selected.append((f, relative))
    return selected


def deliver(root, task_id, revision=None):
    from .source_workspaces import require_current
    require_current(task_id)
    with s.lock(root):
        if tasks.load(root, task_id)['job_id'] is None:
            raise ValueError('formal delivery requires actual job/JD')
        folder, work = tasks.get_revision(root, task_id, revision)
        revision = work['revision']
        if work['purpose'] == 'intermediate':
            raise ValueError('intermediate artifact cannot be formally delivered')
        html = render.binding(root, task_id, revision)
        pdf = render.binding(root, task_id, revision, pdf=True)
        require_review(root, task_id, revision, 'content-page', html)
        require_review(root, task_id, revision, 'pdf', pdf)
        _require_technical_checks(root, folder, pdf=True)
        base = f"交付/{tasks.task_path(task_id).split('/')[-1]}/{revision}"
        reg_rel = base + '/登记.json'
        registration = s.path(root, reg_rel)
        row = {'task': task_id, 'revision': revision, 'path': base, 'binding': pdf, 'state': 'delivered', 'submission': 'not implied by delivery'}
        if registration.exists():
            existing = s.read_json(registration)
            if existing != row:
                raise ValueError('delivered work changed')
            for name, expected in pdf['files'].items():
                target = s.path(root, name) if assets.is_pool_path(name) else s.path(root, base + '/' + name)
                if not s.is_file(target) or render.digest(s.read_bytes(target)) != expected:
                    raise ValueError('locked delivery changed: ' + name)
        else:
            for name, expected in pdf['files'].items():
                if assets.is_pool_path(name):
                    pool_file = s.path(root, name)
                    if not s.is_file(pool_file) or render.digest(s.read_bytes(pool_file)) != expected:
                        raise ValueError('bound asset missing or changed: ' + name)
            changes = {reg_rel: s.json_bytes(row)}
            for f, relative in _deliverable_files(folder, set(pdf['files'])):
                s.path(folder, relative)
                changes[base + '/' + relative] = f.read_bytes()
            s.commit(root, changes)
        try:
            if s.is_file(index_db.db_path(root)):
                index_db.upsert_delivery(root, task_id, revision, reg_rel, base + '/resume.pdf', row['state'])
        except (sqlite3.Error, OSError, ValueError) as exc:
            row['index_sync_warning'] = recovery.index_sync_warning(root, '交付', exc)
        return row
