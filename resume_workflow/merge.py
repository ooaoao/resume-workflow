"""Merge explicitly selected saved新版业务 roots without changing identities."""
import os
from pathlib import Path
from . import assets, index_db, legacy, recovery, storage as s, workspace_layout

DOMAINS = workspace_layout.CORE_DOMAINS
_WEBCOPY_PAIR = {relative for relative in workspace_layout.CONFLICT_PROTECTED_FILES
                 if relative.startswith('网申资料/')}


def _path_key(relative):
    return os.path.normcase(relative)


def _declared_dependencies(source, transfers):
    for relative in transfers:
        member = Path(relative)
        parts = member.parts
        yield from recovery.extract_application_report_refs(source, relative)
        if parts[0] != '任务':
            continue
        is_review = member.parent.name == '审查' and member.suffix == '.json'
        folder = member.parent.parent if is_review else member.parent
        # Current revisions have a 版本 directory. Also accept flat saved revisions.
        if len(folder.parts) != 3 and not (len(folder.parts) == 4 and folder.parts[2] == '版本'):
            continue
        if not is_review and member.name not in ('content.json', '作品.json'):
            continue
        row = s.read_json(s.path(source, relative))
        work_folder = s.path(source, folder.as_posix())
        if is_review:
            report = row.get('report')
            if report:
                yield s.path(work_folder, report).relative_to(source).as_posix()
        elif member.name == 'content.json':
            for key, resource in row.get('resources', {}).items():
                if resource is None or (isinstance(resource, str) and not resource.strip()):
                    continue
                if not isinstance(resource, str):
                    raise ValueError(f'invalid resource path in {relative} ({key}): {resource!r}')
                yield assets.resolve_asset(source, work_folder, resource).relative_to(source).as_posix()
        elif row.get('kind') == 'structured':
            yield (folder / 'content.json').as_posix()


def _job_id_from_rel(relative):
    parts = Path(relative).parts
    if len(parts) == 3 and parts[0] == '岗位' and parts[2] == '岗位.json':
        return parts[1]
    if len(parts) == 5 and parts[0] == '岗位' and parts[1] == '批次' and parts[4] == '岗位.json':
        return parts[3]
    return None


def _precheck_transfers(root, source, transfers, replaceable):
    transfer_keys = {_path_key(p) for p in transfers}
    dependencies = set(_declared_dependencies(source, transfers))
    conflicts = set()
    missing = []
    # Check cross-layout job_id collisions between incoming transfers and existing target root
    from . import jobs as jobs_mod
    seen_incoming_jobs = {}
    for relative in transfers:
        jid = _job_id_from_rel(relative)
        if jid is None:
            continue
        if jid in seen_incoming_jobs and _path_key(seen_incoming_jobs[jid]) != _path_key(relative):
            conflicts.add(relative)
            conflicts.add(seen_incoming_jobs[jid])
            continue
        seen_incoming_jobs[jid] = relative
        existing_rel = f'{jobs_mod.job_dir_rel(root, jid)}/岗位.json'
        if s.is_file(s.path(root, existing_rel)) and _path_key(existing_rel) != _path_key(relative):
            conflicts.add(relative)
            conflicts.add(existing_rel)
    for relative in sorted(set(transfers) | dependencies):
        incoming, target = s.path(source, relative), s.path(root, relative)
        if relative in dependencies:
            if not s.is_file(incoming):
                missing.append(relative + ' (missing from source)')
                continue
            if _path_key(relative) not in transfer_keys and not s.exists(target):
                missing.append(relative + ' (outside transfers and missing from target)')
                continue
        elif relative in replaceable:
            continue
        if s.exists(target) and not recovery.same_file(incoming, target):
            conflicts.add(relative)
    if missing:
        raise ValueError('merge dependencies unavailable: ' + ', '.join(missing))
    return conflicts


def import_saved(root, identity, spec):
    if spec.get('mode') == 'preserve-source':
        from .source_workspaces import preserve
        return preserve(root, identity, spec)
    if spec.get('mode', 'merge') != 'merge':
        raise ValueError('saved root mode must be merge or preserve-source')
    from .jobs import business_id
    identity = business_id(identity)
    root = Path(root).absolute()
    source = Path(spec['source_root']).absolute()
    s.path(source, '')
    target_key, source_key = (recovery.canonical_root(location) for location in (root, source))
    if (not s.is_dir(source) or target_key == source_key
            or target_key in source_key.parents or source_key in target_key.parents):
        raise ValueError('existing, disjoint saved data root required')
    kind = spec['source_kind']
    if kind not in ('real', 'synthetic') or spec['target_kind'] != kind:
        raise ValueError('real and synthetic current facts must not be merged')
    choices = spec.get('materials', {})
    if any(name not in ('背景', '兴趣', '偏好') or value not in ('keep', 'incoming') for name, value in choices.items()):
        raise ValueError('materials must map 背景/兴趣/偏好 to keep or incoming')
    record = f'迁入/{identity}/新版归并.json'
    first, second = (root, source) if str(target_key) < str(source_key) else (source, root)
    with s.lock(first), s.lock(second):
        for location in (root, source):
            label = s.path(location, '资料身份.json')
            if s.exists(label) and s.read_json(label)['kind'] != kind:
                raise ValueError('declared data kind conflicts with the saved root identity')
        recovery.assert_ready(source)
        recovery.assert_ready(root)
        files = [relative for relative in workspace_layout.iter_domain_files(source, domains=DOMAINS)
                 if not recovery.is_derived_index_path(relative)]
        incoming_files = set(files)
        originals = {row['path'] for row in legacy.source_records(source, mode='in-place', authoritative=True)}
        if record in incoming_files:
            raise s.Conflict('choose a merge ID distinct from the incoming migration identity')
        saved = s.path(root, record)
        if saved.exists():
            previous = s.read_json(saved)
            if previous['source_root'] != str(source) or previous['materials'] != choices:
                raise s.Conflict('merge identity/input differs; retain the original specification')
        skipped = set()
        conflicts = set()
        expected_materials = {}
        for name in ('背景', '兴趣', '偏好'):
            main = f'主资料/{name}.md'
            if main not in incoming_files:
                continue
            current = s.path(root, main)
            same = current.exists() and recovery.same_file(s.path(source, main), current)
            archived = s.path(root, f'历史/归并/{identity}/existing/{name}.md')
            if (choices.get(name) == 'incoming' and archived.exists() and current.exists()
                    and not same and not recovery.same_file(archived, current)):
                raise s.Conflict('current material edited since partial merge: ' + main)
            if current.exists() and not same and name not in choices:
                conflicts.add(main)
            choose_keep = current.exists() and (choices.get(name) == 'keep' or (same and name not in choices))
            if choose_keep:
                skipped.update((main, f'历史/主资料/{name}/current.json', f'索引/资料/{name}.json'))
        transfers = [relative for relative in files if relative not in skipped]
        missing = []
        for relative in sorted(originals.difference(transfers)):
            original, target = s.path(source, relative), s.path(root, relative)
            if not original.is_file() or not target.is_file():
                missing.append(relative)
            elif not recovery.same_file(original, target):
                conflicts.add(relative)
        if missing:
            raise ValueError('source and target historical originals must already be present; affected sources: ' + str(missing))
        replaceable = {f'{prefix}/{name}{suffix}' for name, choice in choices.items() if choice == 'incoming'
                       for prefix, suffix in (('主资料', '.md'), ('历史/主资料', '/current.json'), ('索引/资料', '.json'))}
        for relative in replaceable:
            expected_materials[relative] = s.raw(s.path(root, relative))
        conflicts.update(_precheck_transfers(root, source, transfers, replaceable))
        if conflicts.intersection(_WEBCOPY_PAIR):
            conflicts.update(_WEBCOPY_PAIR)
        if conflicts:
            return {'status': 'conflict', 'conflicts': sorted(conflicts),
                    'meaning': 'no business files copied; resolve material choices, baseline or identity conflicts'}
        state = {'id': identity, 'source_root': str(source), 'materials': choices,
                 'kind': kind, 'state': 'copying saved business', 'copied': 0, 'reused': 0}
        s.commit(root, {record: s.json_bytes(state), '资料身份.json': s.json_bytes({'kind': kind})})
        # Both raw current files are retained before choosing the unique current.
        for name in ('背景', '兴趣', '偏好'):
            for label, location in (('incoming', source), ('existing', root)):
                p = s.path(location, f'主资料/{name}.md')
                archived = s.path(root, f'历史/归并/{identity}/{label}/{name}.md')
                if p.is_file() and not archived.exists():
                    s.commit(root, {archived.relative_to(root).as_posix(): p.read_bytes()},
                             {archived.relative_to(root).as_posix(): None})
        try:
            for relative in transfers:
                incoming = s.path(source, relative)
                target = s.path(root, relative)
                observed = s.raw(target)
                if relative in expected_materials and observed != expected_materials[relative]:
                    raise s.Conflict('material changed during merge: ' + relative)
                if target.exists() and recovery.same_file(incoming, target):
                    state['reused'] += 1
                    continue
                if observed is not None and relative not in replaceable:
                    raise s.Conflict('destination changed during merge: ' + relative)
                stamp = incoming.stat()
                data = incoming.read_bytes()
                after = incoming.stat()
                if (stamp.st_size, stamp.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise s.Conflict('source changed during merge: ' + relative)
                # One object at a time, through the existing save/conflict boundary.
                s.commit(root, {relative: data}, {relative: observed})
                state['copied'] += 1
            state['state'] = 'saved business merged; identities and historical meanings retained'
        except (OSError, ValueError) as exc:
            state.update(state='partial; retry the same specification', error=str(exc))
            s.commit(root, {record: s.json_bytes(state)})
            raise
        s.commit(root, {record: s.json_bytes(state)})
        try:
            if s.is_file(index_db.db_path(root)):
                index_db.rebuild(root)
        except Exception as exc:
            # A derived cache failure cannot roll back the recorded business merge.
            state['index_sync_warning'] = recovery.index_sync_warning(root, '归并', exc)
    return state
