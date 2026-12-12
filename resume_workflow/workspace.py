"""Locate one current data root from the user's system directory."""
import os
from collections import Counter
from datetime import datetime
from pathlib import Path
from . import storage as s


def config_path(explicit=None):
    return Path(explicit).absolute() if explicit else Path.cwd() / 'workspace.json'


def _data_root(root):
    # Check the supplied path before collapsing '..' so links cannot disappear.
    s.path(root, '')
    return Path(os.path.abspath(root))


def configure(config, root):
    config = config_path(config)
    config = s.path(config.parent, config.name)
    root = _data_root(root)
    configured = config.exists()
    if configured and resolve(config=config) != root:
        raise FileExistsError('workspace configuration already exists: ' + str(config))
    directories = [s.path(root, name) for name in ('配置', '主资料', '网申资料')]
    for directory in directories:
        s.mkdir(directory)
    if not configured:
        s.atomic(config, s.json_bytes({'data_root': str(root)}))
    return {'config': str(config), 'data_root': str(root)}


def resolve(explicit_root=None, config=None):
    if explicit_root is not None:
        root = explicit_root
    else:
        location = config_path(config)
        declared = s.read_json(location)['data_root']
        root = location.parent / declared
    return _data_root(root)


def quality_references(root):
    """Optional root-local page examples, never candidate facts or draft basis."""
    config = s.path(root, '参照/登记.json')
    if not config.exists():
        return []
    rows = s.read_json(config)
    if not isinstance(rows, list):
        raise ValueError(str(config) + ': reference list required')
    import pymupdf
    result = []
    for row in rows:
        if not isinstance(row, dict) or any(
                not isinstance(row.get(key), str) or not row[key].strip()
                for key in ('name', 'purpose', 'pdf', 'preview')):
            raise ValueError(str(config) + ': each reference requires name/purpose/pdf/preview strings')
        files = {}
        for key in ('pdf', 'preview'):
            file = s.path(root, row[key])
            if not file.is_file():
                raise FileNotFoundError('quality reference file missing: ' + str(file))
            try:
                if key == 'pdf':
                    with pymupdf.open(file) as document:
                        if not document.is_pdf or document.needs_pass or document.page_count < 1:
                            raise ValueError('readable, unencrypted PDF required')
                        document.load_page(0)
                else:
                    pymupdf.Pixmap(file)
            except (OSError, RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase) as exc:
                raise ValueError('unreadable quality reference: ' + str(file) + ': ' + str(exc)) from exc
            files[key] = str(file)
        result.append({**row, **files})
    return result


def _task_lists(root):
    from . import tasks
    rows = []
    for manifest in s.path(root, '任务').glob('*/任务.json'):
        task_id = manifest.parent.name
        row = {'id': task_id}
        updated = None
        try:
            task = tasks.load(root, task_id)
            updated = task.get('updated_at')
            for key in ('job_title', 'title', 'job_id'):
                if isinstance(task.get(key), str) and task[key]:
                    row[key] = task[key]
                    break
            tasks.check_task_inputs(root, task_id, task)
            status = task.get('status') or task.get('adoption') or 'unknown'
            if not isinstance(status, str):
                raise ValueError('任务状态须为字符串')
            needs_review = bool(task.get('needs_review')) or status in ('needs_review', 'unavailable')
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            row['error'] = str(exc)[:160]
            status = 'unavailable'
            needs_review = True
        row['status'] = status
        try:
            timestamp = datetime.fromisoformat(updated).timestamp()
        except (TypeError, ValueError, OSError, OverflowError):
            try:
                timestamp = s.stat_path(manifest, follow_symlinks=False).st_mtime
            except OSError as exc:
                timestamp = float('-inf')
                row.update(status='unavailable', error=str(exc)[:160])
                needs_review = True
        rows.append((timestamp, row, needs_review))
    rows.sort(key=lambda item: (item[0], item[1]['id']), reverse=True)
    attention_rows = [(timestamp, row) for timestamp, row, needs_review in rows if needs_review]
    attention_rows.sort(key=lambda item: (item[1]['status'] == 'unavailable', item[0], item[1]['id']), reverse=True)
    attention = [row for _, row in attention_rows]
    return {
        'tasks_summary': {'total': len(rows), 'by_status': dict(Counter(row['status'] for _, row, _ in rows)),
                          'needs_review_count': len(attention)},
        'recent_tasks': [row for _, row, _ in rows[:3]],
        'attention_tasks': attention[:3],
    }


def show(root, *, summary=False):
    from . import materials, tasks, migration, profile_config, records
    from .source_workspaces import historical_tasks

    def artifacts(folder):
        return {name: str(folder / name) for name in ('resume.html', 'resume.pdf', 'html_preview.png', 'pdf_preview.png')
                if (folder / name).is_file()}

    def optional_file(relative):
        path = s.path(root, relative)
        return {'path': str(path), 'exists': s.is_file(path)}

    def legacy_roots():
        return [str(p) for p in root.iterdir() if p.is_dir() and p.name in migration.ROOTS] if root.exists() else []

    if summary:
        from . import webcopy
        from .source_workspaces import catalog
        reference_list = s.path(root, '参照/登记.json')
        wc = optional_file(webcopy.DEFAULT_WEBCOPY_REL)
        material_files = {name: optional_file(materials.rel(name)) for name in ('背景', '兴趣', '偏好')}
        if wc['exists']:
            if material_files['背景']['exists']:
                wc.update(webcopy.status_summary(root))
            else:
                wc['status'] = 'missing_source'
        return {
            'data_root': str(root),
            'profile_config': optional_file(profile_config.PROFILE_REL),
            'personal_guide': optional_file('主资料/个人制稿习惯.md'),
            'materials': material_files,
            **_task_lists(root),
            'deliveries_count': sum(1 for p in s.path(root, '交付').glob('*/*/登记.json') if s.is_file(p)),
            'webcopy': wc,
            'references_count': len(s.read_json(reference_list)) if reference_list.exists() else 0,
            'historical_tasks_count': sum(len(row['tasks']) for row in catalog(root)),
            'legacy_roots': legacy_roots(),
        }

    references = quality_references(root)
    app_index = records.applications_by_task(root)
    opened = []
    for p in s.path(root, '任务').glob('*/任务.json'):
        try:
            task = tasks.open_task(root, p.parent.name, applications_index=app_index)
        except FileNotFoundError as exc:
            task = tasks.load(root, p.parent.name)
            task.update(status='unavailable', error=str(exc),
                        needs_review=[{'missing_path': exc.filename}])
        if task['current_revision']:
            folder = s.path(root, tasks.revision_path(task['id'], task['current_revision']))
            if (folder / '作品.json').is_file():
                task['artifacts'] = artifacts(folder)
        opened.append(task)
    return {
        'data_root': str(root),
        'references': references,
        'profile_config': optional_file(profile_config.PROFILE_REL),
        'personal_guide': optional_file('主资料/个人制稿习惯.md'),
        'materials': {name: str(s.path(root, materials.rel(name))) for name in ('背景', '兴趣', '偏好')},
        'tasks': opened,
        'historical_tasks': historical_tasks(root),
        'deliveries': [{'registration': str(p), 'artifacts': artifacts(p.parent)}
                       for p in s.path(root, '交付').glob('*/*/登记.json')],
        'legacy_roots': legacy_roots(),
    }
