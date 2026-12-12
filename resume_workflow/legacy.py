"""Explicit original intake, preserving legacy meaning rather than old authority."""
from pathlib import Path
from datetime import datetime, timezone
from . import profile_config, storage as s

_LEGACY_RUNTIME_PREFIXES = ()


def _normalize_prefixes(prefixes):
    if not prefixes:
        return ()
    out = []
    for item in prefixes:
        if isinstance(item, (str, Path)):
            parts = Path(item).parts
        elif isinstance(item, (tuple, list)):
            parts = tuple(str(p) for p in item if str(p))
        else:
            continue
        if parts:
            out.append(parts)
    return tuple(out)


def runtime_path(path, extra_prefixes=()):
    p = Path(path)
    parts = p.parts
    all_prefixes = _LEGACY_RUNTIME_PREFIXES + _normalize_prefixes(extra_prefixes)
    if any(parts[:len(prefix)] == prefix for prefix in all_prefixes):
        return True
    return any(part in ('__pycache__', '_mechanism', '_cache', 'memory-bank', 'node_modules', 'chrome-print-profile')
               or part.startswith(('browser-profile', 'chrome-profile', '.browser-')) for part in parts)


def tree_entries(root, directory, *, skip_runtime=False, extra_prefixes=None):
    root = Path(root).absolute()
    directory = Path(directory).absolute()
    if skip_runtime and extra_prefixes is None:
        extra_prefixes = _normalize_prefixes(profile_config.load_profile(root)['legacy_exclude_prefixes'])
    relative = directory.relative_to(root) if directory.is_relative_to(root) else None
    if skip_runtime and relative is not None and runtime_path(relative, extra_prefixes=extra_prefixes):
        return
    with s.scandir(directory) as scan:
        children = []
        for entry in sorted(scan, key=lambda item: item.name):
            child = directory / entry.name
            relative = child.relative_to(root) if child.is_relative_to(root) else None
            if skip_runtime and relative is not None and runtime_path(relative, extra_prefixes=extra_prefixes):
                continue
            metadata = entry.stat(follow_symlinks=False)
            is_directory = not s.is_linked(metadata) and entry.is_dir(follow_symlinks=False)
            children.append((child, is_directory))
    for child, is_real_directory in children:
        yield child, is_real_directory
        if is_real_directory:
            yield from tree_entries(root, child, skip_runtime=skip_runtime, extra_prefixes=extra_prefixes)


def _normalize_source_row(row):
    raw_id = row.get('identity') if row.get('identity') is not None else row.get('id')
    clean_id = raw_id.split('::', 1)[0] if isinstance(raw_id, str) and '::' in raw_id else raw_id
    rel_p = row.get('path') if row.get('path') is not None else row.get('rel_path')
    rel_p = str(rel_p).replace('\\', '/') if rel_p else rel_p
    rel_file = row.get('relation') if row.get('relation') is not None else row.get('relation_rel')
    rel_file = str(rel_file).replace('\\', '/') if rel_file else rel_file
    state_val = row.get('state')
    if state_val is None:
        state_val = 'complete'
    out = dict(row)
    out.update({
        'path': rel_p,
        'rel_path': rel_p,
        'legacy_id': row.get('legacy_id'),
        'role': row.get('role'),
        'mode': row.get('mode'),
        'id': clean_id,
        'identity': clean_id,
        'original': row.get('original'),
        'relation': rel_file,
        'relation_rel': rel_file,
        'state': state_val,
    })
    return out


def source_records(root, *, legacy_id=None, rel_path=None, mode=None, authoritative=False):
    """Read source relations, bypassing the derived index when requested."""
    from . import index_db
    root = Path(root).absolute()
    norm_rel = str(rel_path).replace('\\', '/') if rel_path else None
    if not authoritative and s.is_file(index_db.db_path(root)):
        rows = index_db.query_legacy_sources(
            root, legacy_id=legacy_id, rel_path=norm_rel, mode=mode,
        )
        return [_normalize_source_row(row) for row in rows]
    index = s.path(root, '来源/来源关系.json')
    rows = s.read_json(index) if s.exists(index) else []
    for shard in s.path(root, '来源/关系').glob('*'):
        shard = s.path(root, shard.relative_to(root).as_posix())
        if s.is_dir(shard):
            for member in shard.glob('*.json'):
                rows.append(s.read_json(s.path(root, member.relative_to(root).as_posix())))
    result = []
    for row in rows:
        item = _normalize_source_row(row)
        if legacy_id is not None and item.get('legacy_id') != legacy_id:
            continue
        if norm_rel is not None and item.get('path') != norm_rel:
            continue
        if mode is not None and item.get('mode') != mode:
            continue
        result.append(item)
    return result


def register_local(root, sources, *, skip_runtime=False, sync_index=True):
    """Register existing root-local originals without copying their contents."""
    from . import index_db
    root = Path(root).absolute()
    extra_prefixes = (
        _normalize_prefixes(profile_config.load_profile(root)['legacy_exclude_prefixes'])
        if skip_runtime else ()
    )
    rows = []
    with s.lock(root):
        existing = {(row['path'], row['legacy_id'], row['role']): row
                    for row in source_records(root, mode='in-place', authoritative=True)}
        for source in sources:
            directory = Path(source['path']).absolute()
            if not directory.is_relative_to(root):
                raise ValueError('in-place originals must be within the data root')
            relative_directory = directory.relative_to(root)
            if skip_runtime and runtime_path(relative_directory, extra_prefixes=extra_prefixes):
                continue
            directory = s.path(root, relative_directory.as_posix())
            files = (
                tree_entries(root, directory, skip_runtime=skip_runtime, extra_prefixes=extra_prefixes)
                if s.is_dir(directory) else [(directory, False)]
            )
            for file, is_directory in files:
                relative = file.relative_to(root).as_posix()
                if skip_runtime and runtime_path(Path(relative), extra_prefixes=extra_prefixes):
                    continue
                if is_directory:
                    continue
                file = s.path(root, relative)
                stamp = s.stat_path(file)
                key = (relative, source.get('id'), source.get('role', 'original'))
                if key in existing:
                    rows.append(existing[key])
                    continue
                identity = s.uid()
                relation = f'来源/关系/{identity[:2]}/{identity}.json'
                row = {'path': relative, 'original': str(file), 'legacy_id': source.get('id'),
                       'role': key[2], 'identity': identity, 'mode': 'in-place',
                       'source_stat': {'size': stamp.st_size, 'mtime_ns': stamp.st_mtime_ns},
                       'recorded_at': datetime.now(timezone.utc).isoformat(),
                       'state': 'complete', 'relation': relation,
                       'meaning': 'registered existing original; not an independent backup'}
                s.commit(root, {relation: s.json_bytes(row)})
                existing[key] = row
                rows.append(row)
        if sync_index and rows and s.is_file(index_db.db_path(root)):
            index_db.upsert_legacy_sources_batch(root, rows)
    return rows


def import_legacy(root, sources, *, reuse_existing=False, skip_runtime=False, sync_index=True):
    from . import index_db
    extra_prefixes = (
        _normalize_prefixes(profile_config.load_profile(root)['legacy_exclude_prefixes'])
        if skip_runtime else ()
    )
    rows = []
    with s.lock(root):
        by_key = {}
        if reuse_existing:
            for row in source_records(root, authoritative=True):
                if row.get('mode') == 'in-place':
                    continue
                key = (row['original'], row['legacy_id'], row['role'])
                if key not in by_key or row.get('recorded_at', '') > by_key[key].get('recorded_at', ''):
                    by_key[key] = row
        for source in sources:
            p = Path(source['path']).absolute()
            if skip_runtime and runtime_path(Path(p.name), extra_prefixes=extra_prefixes):
                continue
            s.path(p.parent, p.name)
            source_is_directory = s.is_dir(p)
            files = (tree_entries(p, p, skip_runtime=skip_runtime, extra_prefixes=extra_prefixes)
                     if source_is_directory else [(p, False)])
            identity = s.uid()
            for f, is_entry_directory in files:
                if is_entry_directory:
                    continue
                if skip_runtime and runtime_path(f.relative_to(p), extra_prefixes=extra_prefixes):
                    continue
                s.path(f.parent, f.name)
                relative = str(f.relative_to(p)) if source_is_directory else f.name
                dest = f'来源/{identity}/{relative}'
                member_identity = identity
                stamp = s.stat_path(f)
                if reuse_existing:
                    key = (str(f), source.get('id'), source.get('role', 'original'))
                    if key in by_key:
                        match = by_key[key]
                        match_state = match.get('state') or 'complete'
                        accepted = s.path(root, match['path'])
                        signature = {'size': stamp.st_size, 'mtime_ns': stamp.st_mtime_ns}
                        if match_state == 'complete' and match.get('source_stat') == signature and s.is_file(accepted) and s.stat_path(accepted).st_size == stamp.st_size:
                            rows.append(match)
                            continue
                        if match_state != 'written-unverified':
                            data = s.read_bytes(f)
                            if not s.is_file(accepted) or s.read_bytes(accepted) != data:
                                raise ValueError('existing batch source content conflict: ' + str(f))
                            rows.append(match)
                            continue
                        dest = match['path']
                        member_identity = match['identity']
                # Only one source object's bytes are resident/staged per commit.
                data = s.read_bytes(f)
                after = s.stat_path(f)
                if (after.st_size, after.st_mtime_ns) != (stamp.st_size, stamp.st_mtime_ns):
                    raise s.Conflict('source changed during intake: ' + str(f))
                row = {'path': dest, 'original': str(f), 'legacy_id': source.get('id'), 'role': source.get('role', 'original'), 'inherited_review_scope': source.get('review_scope'), 'identity': member_identity,
                       'source_stat': {'size': stamp.st_size, 'mtime_ns': stamp.st_mtime_ns},
                       'recorded_at': datetime.now(timezone.utc).isoformat(), 'state': 'written-unverified'}
                if reuse_existing and key in by_key and by_key[key].get('state') == 'written-unverified':
                    relation = by_key[key]['relation']
                else:
                    record_id = s.uid()
                    relation = f'来源/关系/{record_id[:2]}/{record_id}.json'
                row['relation'] = relation
                s.commit(root, {dest: data, relation: s.json_bytes(row)})
                if s.read_bytes(s.path(root, dest)) != data:
                    raise OSError('source copy differs: ' + dest)
                row['state'] = 'complete'
                s.commit(root, {relation: s.json_bytes(row)})
                rows.append(row)
                by_key[(str(f), source.get('id'), source.get('role', 'original'))] = row
        if sync_index and rows and s.is_file(index_db.db_path(root)):
            index_db.upsert_legacy_sources_batch(root, rows)
    return rows
