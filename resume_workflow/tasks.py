import sqlite3
from hashlib import sha256
from pathlib import Path
from . import storage as s, materials, jobs, assets

def task_path(task_id):
    return f'任务/{jobs.business_id(task_id)}'


def sync_task_index(root, task_row):
    from . import index_db, recovery
    try:
        if not s.is_file(index_db.db_path(root)):
            return {}
        base = s.path(root, f"交付/{task_path(task_row['id']).split('/')[-1]}")
        count = 0
        candidates = []
        if s.is_dir(base):
            for reg in sorted(base.glob('*/登记.json')):
                reg = s.path(root, reg.relative_to(root).as_posix())
                count += 1
                row = s.read_json(reg)
                revision = row.get('revision') or reg.parent.name
                pdf_rel = row.get('pdf_rel') or reg.with_name('resume.pdf').relative_to(root).as_posix()
                pdf_rel = str(pdf_rel).replace('\\', '/')
                if s.is_file(s.path(root, pdf_rel)):
                    candidates.append((s.stat_path(reg).st_mtime_ns, revision, pdf_rel))
        latest_pdf = max(candidates)[2] if candidates else None
        index_db.upsert_task(root, task_row, delivered_count=count, latest_pdf_rel=latest_pdf)
    except (sqlite3.Error, OSError, ValueError) as exc:
        return {'index_sync_warning': recovery.index_sync_warning(root, '任务', exc)}
    return {}


def has_full_jd(job):
    """Apply the drafting gate to current and legacy completeness fields."""
    return (job.get('jd_status') == '全文'
            and not (job.get('missing_fields') or (job.get('legacy') or {}).get('jd_missing_fields')))


def create_task(root, task_id, job_id, author, purpose='resume', legacy_id=None):
    if purpose not in ('resume', 'intermediate'):
        raise ValueError('task purpose: resume/intermediate')
    if job_id is None:
        if purpose != 'intermediate':
            raise ValueError('formal resume requires actual job/JD')
    if not author:
        raise ValueError('author required')
    row = {'id': jobs.business_id(task_id), 'job_id': job_id, 'author': author, 'purpose': purpose, 'legacy_id': legacy_id, 'current_revision': None, 'progress': [], 'adoption': 'prepared'}
    rel = task_path(task_id) + '/任务.json'
    with s.lock(root):
        if job_id is not None and not has_full_jd(jobs.open_job(root, job_id)):
            raise ValueError('制作任务需要全文JD且无缺失字段')
        if s.path(root, rel).exists():
            raise FileExistsError(task_id)
        s.commit(root, {rel: s.json_bytes(row)})
        return {**row, **sync_task_index(root, row)}

def load(root, task_id):
    from .source_workspaces import resolve
    root, task_id, _ = resolve(root, task_id)
    manifest = s.read_json(s.path(root, task_path(task_id) + '/任务.json'))
    if not isinstance(manifest, dict):
        raise ValueError('任务.json 须为 JSON 对象')
    return manifest

def revision_path(task_id, revision):
    return task_path(task_id) + '/版本/' + jobs.business_id(revision)

def get_revision(root, task_id, revision=None):
    from .source_workspaces import resolve
    root, task_id, _ = resolve(root, task_id)
    if revision is None:
        revision = load(root, task_id)['current_revision']
    if revision is None:
        raise ValueError('task has no saved work')
    rel = revision_path(task_id, revision)
    work = s.read_json(s.path(root, rel + '/作品.json'))
    if not isinstance(work, dict):
        raise ValueError('invalid work manifest: expected object')
    return s.path(root, rel), work

def revision_delivery_summary(root, task_id, revision):
    folder, work = get_revision(root, task_id, revision)
    artifacts = {
        name: str(folder / name)
        for name in ('resume.html', 'html_preview.png', 'resume.pdf', 'pdf_preview.png')
        if (folder / name).is_file()
    }
    checks = {}
    for stage, fname in (('html', 'html_check.json'), ('pdf', 'pdf_check.json')):
        chk = folder / fname
        if chk.is_file():
            data = s.read_json(chk)
            checks[stage] = {
                'passed': not data.get('failures'),
                'failures': data.get('failures', []),
                'pages': data.get('pages'),
            }
        else:
            checks[stage] = {'passed': None, 'status': 'missing'}
    reviews = {}
    for kind in ('content-page', 'pdf'):
        rp = folder / '审查' / f'{kind}.json'
        if rp.is_file():
            rdata = s.read_json(rp)
            reviews[kind] = {
                'status': rdata.get('status'),
                'reviewer': rdata.get('reviewer'),
                'report': str(folder / rdata['report']) if rdata.get('report') else None,
            }
        else:
            reviews[kind] = {'status': 'missing'}
    reg_rel = f"交付/{task_path(task_id).split('/')[-1]}/{revision}/登记.json"
    reg_file = s.path(root, reg_rel)
    delivered = {
        'delivered': reg_file.is_file(),
        'registration': str(reg_file) if reg_file.is_file() else None,
    }
    return {
        'revision': revision,
        'author': work.get('author'),
        'kind': work.get('kind'),
        'purpose': work.get('purpose'),
        'material_revisions': work.get('material_revisions', {}),
        'artifacts': artifacts,
        'checks': checks,
        'reviews': reviews,
        'delivered': delivered,
    }


def _delivered_revisions(root, task_id):
    base = s.path(root, f"交付/{task_path(task_id).split('/')[-1]}")
    if not base.is_dir():
        return []
    rows = []
    for reg in sorted(base.glob('*/登记.json')):
        data = s.read_json(reg)
        rev = data.get('revision') or reg.parent.name
        rows.append({
            'revision': rev,
            'state': data.get('state'),
            'path': data.get('path'),
            'registration': str(reg),
            'artifacts': {
                name: str(reg.parent / name)
                for name in ('resume.html', 'html_preview.png', 'resume.pdf', 'pdf_preview.png')
                if (reg.parent / name).is_file()
            },
        })
    return rows


def check_task_inputs(root, task_id, task):
    """Populate review fields from the materials and JD bound to the current revision."""
    task['needs_review'] = []
    task['needs_review_details'] = []
    task['ignored_material_updates'] = []
    if task['current_revision']:
        folder, work = get_revision(root, task_id)
        note_name = f"岗位/{task['job_id']}/备注" if task['job_id'] is not None else None
        entry_bindings = work.get('material_entry_bindings', {})
        for name, revision in work.get('material_revisions', {}).items():
            try:
                cur_mat = materials.peek_material(root, name)
                if cur_mat['revision'] != revision or cur_mat['dirty']:
                    bound = entry_bindings.get(name) if isinstance(entry_bindings, dict) else None
                    if bound:
                        cur_entries = {e['id']: e for e in materials.parse_entries(cur_mat['text'])}
                        affected = []
                        for eid, meta in bound.items():
                            if eid not in cur_entries:
                                affected.append({'id': eid, 'title': meta.get('title'), 'change': 'removed'})
                            elif cur_entries[eid]['sha256'] != meta.get('sha256'):
                                affected.append({'id': eid, 'title': cur_entries[eid]['title'], 'change': 'modified'})
                        if affected:
                            task['needs_review'].append(name)
                            task['needs_review_details'].append({
                                'kind': 'material',
                                'name': name,
                                'scope': 'entries',
                                'captured_revision': revision,
                                'current_revision': cur_mat['revision'],
                                'affected_entries': affected,
                            })
                        else:
                            task['ignored_material_updates'].append({
                                'name': name,
                                'captured_revision': revision,
                                'current_revision': cur_mat['revision'],
                                'bound_entry_ids': list(bound.keys()),
                                'reason': 'bound entries unchanged',
                            })
                    else:
                        snap_rel = '依据/岗位备注.md' if name == note_name else f'依据/主资料/{name}.md'
                        snap_file = folder / snap_rel
                        changed_entries = (
                            materials.diff_entries(snap_file.read_text(encoding='utf-8-sig'), cur_mat['text'])
                            if snap_file.is_file() else None
                        )
                        task['needs_review'].append(name)
                        detail = {
                            'kind': 'material',
                            'name': name,
                            'scope': 'file',
                            'captured_revision': revision,
                            'current_revision': cur_mat['revision'],
                        }
                        if changed_entries is not None:
                            detail['changed_entries'] = changed_entries
                        task['needs_review_details'].append(detail)
            except ValueError as exc:
                task['needs_review'].append({'material': name, 'error': str(exc)})
                task['needs_review_details'].append({'kind': 'material', 'name': name, 'error': str(exc)})
        if note_name and note_name not in work.get('material_revisions', {}):
            try:
                cur_note = materials.peek_material(root, note_name)
                if cur_note['exists']:
                    task['needs_review'].append(note_name)
                    task['needs_review_details'].append({
                        'kind': 'material',
                        'name': note_name,
                        'scope': 'file',
                        'captured_revision': None,
                        'current_revision': cur_note['revision'],
                        'changed_entries': materials.diff_entries('', cur_note['text']),
                    })
            except ValueError as exc:
                task['needs_review'].append({'material': note_name, 'error': str(exc)})
                task['needs_review_details'].append({'kind': 'material', 'name': note_name, 'error': str(exc)})
        if task['job_id'] is not None:
            job = jobs.open_job(root, task['job_id'])
            current_jd = s.path(root, job['jd']).read_bytes()
            if current_jd != (folder / '依据/JD.md').read_bytes():
                task['needs_review'].append('JD')
                task['needs_review_details'].append({
                    'kind': 'jd',
                    'job_id': task['job_id'],
                    'reason': 'current JD differs from revision snapshot',
                })


def _open_task_summary(root, task_id, applications_index=None, *, locked=False):
    if '::' in str(task_id):
        from .source_workspaces import describe_task
        return describe_task(root, task_id)
    from . import records
    task = load(root, task_id)
    check_task_inputs(root, task_id, task)
    if task['current_revision']:
        task['current_work_summary'] = revision_delivery_summary(root, task_id, task['current_revision'])
    else:
        task['current_work_summary'] = None
    task['delivered_revisions'] = _delivered_revisions(root, task_id)
    linked = records.applications_for_task(
        root, task_id, explicit_ids=task.get('application_ids', []), index=applications_index)
    task['linked_applications'] = linked
    task['submitted_application_count'] = sum(
        1 for entry in linked if entry['interpreted']['submission_confirmed'])
    if task.get('submission') == 'submitted' and task['submitted_application_count'] == 0:
        task['legacy_unlinked_submission'] = True
    return task


def open_task(root, task_id, applications_index=None, *, locked=False):
    return _open_task_summary(root, task_id, applications_index=applications_index, locked=locked)

def save_revision(root, task_id, spec, author, *, expected_jd_sha256=None):
    """Save structured content/config and actual source snapshots, without judging prose."""
    with s.lock(root):
        task = load(root, task_id)
        if task['job_id'] is None:
            raise ValueError('structured resume requires job/JD; use import-artifact for standalone HTML')
        job = jobs.open_job(root, task['job_id'])
        if not has_full_jd(job):
            raise ValueError('正式简历保存需要当前全文JD且无缺失字段；旧作品仍可查询')
        jd = s.read_bytes(s.path(root, job['jd']))
        if expected_jd_sha256 and sha256(jd).hexdigest() != expected_jd_sha256:
            raise s.Conflict('JD changed since migration validation: ' + task['job_id'])
        current = task['current_revision']
        if 'base_revision' in spec and spec['base_revision'] != current:
            raise ValueError('task revision conflict')
        if not author:
            raise ValueError('author required')
        revision = s.uid()
        base = revision_path(task_id, revision)
        changes = {}
        bindings = {}
        material_texts = {}
        for name in spec.get('materials', []):
            if materials.is_job_note(name) and not s.is_file(s.path(root, materials.rel(name, root=root))):
                continue
            mat = materials.accept_material(root, name)
            bindings[name] = mat['revision']
            material_texts[name] = mat['text']
            changes[f'{base}/依据/主资料/{name}.md'] = mat['text'].encode('utf8')
        for name, historical in spec.get('basis_materials', {}).items():
            if name in bindings:
                raise ValueError('choose current or historical basis for each material')
            text = materials.version(root, name, historical)
            bindings[name] = historical
            material_texts[name] = text
            changes[f'{base}/依据/主资料/{name}.md'] = text.encode('utf8')
        sources = []
        for i, source in enumerate(spec.get('sources', [])):
            p = s.path(root, source)
            if not p.is_file():
                raise ValueError('source must be a local accepted file: ' + source)
            dest = f'依据/来源/{i}-{p.name}'
            changes[f'{base}/{dest}'] = p.read_bytes()
            sources.append({'source': source, 'snapshot': dest})
        content = dict(spec['content'])
        resources = content.get('resources', {})
        copied = {}
        for key, source in resources.items():
            p = Path(source)
            if not p.is_absolute():
                p = s.path(root, source)
            pool_rel, raw = assets.stage_asset(root, p)
            if raw is not None and pool_rel not in changes:
                changes[pool_rel] = raw
            copied[key] = pool_rel
        if resources:
            content['resources'] = copied
        changes[f'{base}/依据/JD.md'] = jd
        note_name = f"岗位/{task['job_id']}/备注"
        if note_name in bindings:
            note_text = materials.version(root, note_name, bindings[note_name])
            material_texts[note_name] = note_text
            changes[f'{base}/依据/岗位备注.md'] = note_text.encode('utf8')
        elif s.is_file(s.path(root, materials.rel(note_name, root=root))):
            note = materials.accept_material(root, note_name)
            bindings[note_name] = note['revision']
            material_texts[note_name] = note['text']
            changes[f'{base}/依据/岗位备注.md'] = note['text'].encode('utf8')
        changes[f'{base}/依据/岗位.json'] = s.json_bytes(job)
        work = {'revision': revision, 'author': author, 'kind': 'structured', 'material_revisions': bindings, 'sources': sources, 'education': spec.get('education', []), 'selection_notes': spec.get('selection_notes', ''), 'previous_revision': current, 'purpose': task['purpose']}
        if spec.get('material_entries') is not None:
            mat_entries_spec = spec['material_entries']
            if not isinstance(mat_entries_spec, dict):
                raise ValueError('material_entries must be a dict mapping material name to entry IDs')
            entry_bindings = {}
            for mat_name, entry_ids in mat_entries_spec.items():
                if mat_name not in bindings:
                    raise ValueError(f'material_entries references unbound material: {mat_name}')
                if not isinstance(entry_ids, list) or not entry_ids:
                    raise ValueError(f'material_entries[{mat_name!r}] must be a non-empty list of entry IDs')
                parsed = {e['id']: e for e in materials.parse_entries(material_texts[mat_name])}
                mat_map = {}
                for eid in entry_ids:
                    if not isinstance(eid, str) or eid not in parsed:
                        raise ValueError(f'unknown material entry {mat_name}:{eid}')
                    if eid not in mat_map:
                        mat_map[eid] = {
                            'title': parsed[eid]['title'],
                            'chapter': parsed[eid]['chapter'],
                            'sha256': parsed[eid]['sha256'],
                        }
                entry_bindings[mat_name] = mat_map
            if entry_bindings:
                work['material_entry_bindings'] = entry_bindings
        if 'source_work' in spec:
            work['source_work'] = spec['source_work']
        changes[f'{base}/content.json'] = s.json_bytes(content)
        changes[f'{base}/config.json'] = s.json_bytes(spec['config'])
        changes[f'{base}/作品.json'] = s.json_bytes(work)
        task['current_revision'] = revision
        changes[task_path(task_id) + '/任务.json'] = s.json_bytes(task)
        s.commit(root, changes)
        return {'revision': revision, 'path': base, 'stage': 'saved; not independently reviewed',
                **sync_task_index(root, task)}

def import_artifact(root, task_id, html_file, author, purpose, sources, source_work=None):
    if purpose not in ('intermediate', 'resume'):
        raise ValueError('purpose must be intermediate/resume')
    raw = Path(html_file).read_bytes()
    raw.decode('utf-8-sig')
    return _import_artifact(root, task_id, raw, author, purpose, sources, source_work)


def _import_artifact(root, task_id, raw, author, purpose, sources, source_work=None, *, reuse_unchanged=False):
    with s.lock(root):
        task = load(root, task_id)
        if task['job_id'] is None and purpose != 'intermediate':
            raise ValueError('no-JD task supports intermediate artifacts only')
        if reuse_unchanged and (task['job_id'] is not None or task['purpose'] != 'intermediate'):
            raise ValueError('standalone conversion ID belongs to a different task')
        job = jobs.open_job(root, task['job_id']) if task['job_id'] is not None else None
        if purpose == 'resume' and not has_full_jd(job):
            raise ValueError('formal resume import requires current full JD')
        sources = list(sources)
        source_bytes = {source: s.path(root, source).read_bytes() for source in dict.fromkeys(sources)}
        if reuse_unchanged and task['current_revision']:
            folder, work = get_revision(root, task_id, task['current_revision'])
            if (work['kind'] == 'html' and work.get('author') == author
                    and (folder / 'resume.html').read_bytes() == raw
                    and _same_import_sources(folder, work['sources'], source_bytes)):
                return {'revision': work['revision']}
        revision = s.uid()
        base = revision_path(task_id, revision)
        changes = {f'{base}/resume.html': raw}
        refs = []
        for i, source in enumerate(sources):
            dest = f'依据/来源/{i}-{Path(source).name}'
            changes[f'{base}/{dest}'] = source_bytes[source]
            refs.append({'source': source, 'snapshot': dest})
        if job is not None:
            changes[f'{base}/依据/JD.md'] = s.path(root, job['jd']).read_bytes()
        work = {'revision': revision, 'kind': 'html', 'author': author, 'purpose': purpose,
                'sources': refs, 'material_revisions': {}, 'previous_revision': task['current_revision']}
        if source_work is not None:
            work['source_work'] = source_work
        changes[f'{base}/作品.json'] = s.json_bytes(work)
        task['current_revision'] = revision
        changes[task_path(task_id) + '/任务.json'] = s.json_bytes(task)
        s.commit(root, changes)
        return {'revision': revision, 'path': base, 'stage': 'imported; not independently reviewed',
                **sync_task_index(root, task)}


def _same_import_sources(folder, refs, source_bytes):
    if {ref['source'] for ref in refs} != source_bytes.keys():
        return False
    digests = {source: sha256(raw).digest() for source, raw in source_bytes.items()}
    for ref in refs:
        snapshot = s.path(folder, ref['snapshot'])
        if not s.is_file(snapshot) or sha256(snapshot.read_bytes()).digest() != digests[ref['source']]:
            return False
    return True


def versions(root, task_id):
    from .source_workspaces import resolve
    workspace_root = Path(root).absolute()
    root, task_id, _ = resolve(root, task_id)
    task = load(root, task_id)
    result = []
    for p in sorted(s.path(root, task_path(task_id) + '/版本').glob('*/作品.json')):
        work = s.read_json(p)
        result.append({**work, 'path': str(p.parent.relative_to(workspace_root)), 'current': work['revision'] == task['current_revision']})
    return result


def export_spec(root, task_id, revision=None, refresh_materials=False):
    from .source_workspaces import resolve
    root_abs = Path(root).absolute()
    task_root, _, _ = resolve(root, task_id)
    folder, work = get_revision(root, task_id, revision)
    if work['kind'] != 'structured':
        raise ValueError('HTML work is continued by importing a new HTML revision')
    content = s.read_json(folder / 'content.json')
    content['resources'] = {
        key: assets.resolve_asset(task_root, folder, rel).relative_to(root_abs).as_posix()
        for key, rel in content.get('resources', {}).items()
    }
    mapping = {row['source']: str((folder / row['snapshot']).relative_to(root)) for row in work['sources']}
    education = s.read_json(folder / '作品.json').get('education', [])
    for row in education:
        row['source']['path'] = mapping[row['source']['path']]
    result = {
        'base_revision': load(root, task_id)['current_revision'],
        'source_revision': work['revision'], 'content': content,
        'config': s.read_json(folder / 'config.json'), 'sources': list(mapping.values()),
        'education': education, 'selection_notes': work.get('selection_notes', ''),
    }
    if work.get('material_entry_bindings'):
        result['material_entries'] = {
            name: list(entries.keys())
            for name, entries in work['material_entry_bindings'].items()
        }
    if refresh_materials:
        result['materials'] = list(work.get('material_revisions', {}))
    else:
        result['basis_materials'] = work.get('material_revisions', {})
    return result


def inputs(root, task_id, revision=None, from_task=None, reuse='layout'):
    """Current authoring facts and optional, explicitly selected historical input."""
    if reuse not in ('layout', 'draft'):
        raise ValueError('reuse must be layout or draft')
    if revision is None and (from_task is not None or reuse == 'draft'):
        raise ValueError('explicit revision required for historical input')
    from .workspace import quality_references
    from .source_workspaces import resolve
    task_root, local_task, origin = resolve(root, task_id)
    references = quality_references(root)
    with s.lock(root):
        task = load(root, task_id)

        def current_material(name):
            relative = materials.rel(name, root=root)
            if not s.path(root, relative).exists():
                if materials.is_job_note(name):
                    return {
                        'name': name,
                        'path': relative,
                        'exists': False,
                        'text': '',
                        'revision': None,
                        'dirty': False,
                        'status': 'missing',
                    }
                return {'name': name, 'path': relative, 'status': 'missing'}
            return materials.accept_material(root, name)

        job = jobs.open_job(task_root, task['job_id']) if task['job_id'] is not None else None
        if job is not None:
            job = {**job, 'jd_text': s.path(task_root, job['jd']).read_text(encoding='utf-8-sig')
                   if job['jd'] is not None else None}
            if origin and job['jd'] is not None:
                job['jd'] = s.path(task_root, job['jd']).relative_to(root).as_posix()
        if origin and job is not None:
            name = f"岗位/{task['job_id']}/备注"
            note = s.path(task_root, materials.rel(name, root=task_root))
            if note.is_file():
                notes = {'name': name, 'path': note.relative_to(root).as_posix(),
                         'text': note.read_text(encoding='utf-8-sig'), 'scope': 'historical-source'}
                head = s.path(task_root, f'历史/主资料/{name}/current.json')
                if head.exists():
                    accepted_revision = s.read_json(head)['revision']
                    if materials.version(task_root, name, accepted_revision) == notes['text'].replace('\r\n', '\n'):
                        notes['revision'] = accepted_revision
            else:
                notes = {
                    'name': name,
                    'path': note.relative_to(root).as_posix(),
                    'exists': False,
                    'text': '',
                    'revision': None,
                    'scope': 'historical-source',
                    'status': 'missing',
                }
        else:
            notes = current_material(f"岗位/{task['job_id']}/备注") if job is not None else None
        current = {
            'job': job,
            'materials': {name: current_material(name) for name in ('背景', '兴趣', '偏好')},
            'job_notes': notes,
        }
        history = None
        if revision is not None:
            source_task = from_task if from_task is not None else task_id
            source_root, _, _ = resolve(root, source_task)
            root_abs = Path(root).absolute()
            folder, work = get_revision(root, source_task, revision)
            if work['kind'] != 'structured':
                raise ValueError('structured historical input required; HTML continues by import-artifact')
            history = {'task': source_task, 'revision': work['revision'], 'reuse': reuse}
            if reuse == 'layout':
                content = s.read_json(folder / 'content.json')
                history.update(
                    config=s.read_json(folder / 'config.json'),
                    resources={key: assets.resolve_asset(source_root, folder, relative).relative_to(root_abs).as_posix()
                               for key, relative in content.get('resources', {}).items()},
                    resource_purpose=content.get('resource_purpose', 'personal'))
            else:
                history['spec'] = export_spec(root, source_task, revision)
                history['spec']['base_revision'] = task['current_revision']
                basis_materials = {}
                note_name = f"岗位/{load(root, source_task)['job_id']}/备注"
                for name, material_revision in work['material_revisions'].items():
                    relative = ('依据/岗位备注.md' if name == note_name
                                else f'依据/主资料/{name}.md')
                    p = s.path(folder, relative)
                    basis_materials[name] = {'revision': material_revision,
                                             'path': p.relative_to(root).as_posix(),
                                             'text': p.read_text(encoding='utf-8-sig')}
                jd = s.path(folder, '依据/JD.md')
                history['basis'] = {
                    'jd': {'path': jd.relative_to(root).as_posix(), 'text': jd.read_text(encoding='utf-8-sig')},
                    'materials': basis_materials,
                    'sources': history['spec']['sources'],
                }
        if origin:
            task = {**task, 'handle': task_id, 'scope': 'historical'}
            return {'task': task, 'current': current, 'history': history, 'references': references}
        opened = _open_task_summary(root, task_id, locked=True)
        delivery_context = {
            'needs_review': opened['needs_review'],
            'needs_review_details': opened['needs_review_details'],
            'current_work_summary': opened['current_work_summary'],
            'delivered_revisions': opened['delivered_revisions'],
        }
        return {
            'task': task,
            'current': current,
            'history': history,
            'references': references,
            'delivery_context': delivery_context,
        }


def configure(root, task_id, spec):
    if set(spec) - {'legacy_id', 'aliases', 'legacy_history'}:
        raise ValueError('only legacy identity/history fields may be configured')
    with s.lock(root):
        row = load(root, task_id)
        row['progress'].append({'state': 'identity-update', 'previous': {key: row.get(key) for key in spec}})
        row.update(spec)
        s.commit(root, {task_path(task_id) + '/任务.json': s.json_bytes(row)})
        return row


def convert_html(root, task_id, html_file, author, sources=None, chrome=None):
    from . import render
    raw = Path(html_file).read_bytes()
    render.validate_passive(raw.decode('utf-8-sig'))
    existing_path = s.path(root, task_path(task_id) + '/任务.json')
    index_warning = None
    if not existing_path.exists():
        try:
            created = create_task(root, task_id, None, author, 'intermediate')
            index_warning = created.get('index_sync_warning')
        except FileExistsError:
            if not existing_path.exists():
                raise
    imported = _import_artifact(root, task_id, raw, author, 'intermediate', sources or [], reuse_unchanged=True)
    revision = imported['revision']
    index_warning = imported.get('index_sync_warning', index_warning)
    result = {'task': task_id}
    if index_warning:
        result['index_sync_warning'] = index_warning
    html = render.render_html(root, task_id, revision, chrome=chrome)
    if html['check']['failures']:
        return {**result, 'purpose': 'intermediate', 'check': html['check'], 'html': html}
    pdf = render.render_pdf(root, task_id, revision, chrome=chrome)
    return {**result, 'revision': revision,
            'purpose': 'intermediate; not formally delivered', 'check': pdf['check'], 'html': html, 'pdf': pdf}
