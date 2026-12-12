"""Complete copies are published once; failed staging never becomes a snapshot."""
import hashlib
import os
import re
import shutil
from contextlib import nullcontext
from pathlib import Path
from . import storage as s
from .workspace_layout import is_derived_index_path as _layout_derived_index_path

SNAPSHOT = {'format': 'resume-workflow-snapshot/1', 'complete': True}
_SNAPSHOT_FORMAT = 'resume-workflow-snapshot/2'
_CHECKPOINT_FORMAT = 'resume-workflow-checkpoint/2'
INDEX_STALE = '索引/.index-stale'


def canonical_root(value):
    text = str(value)
    if text.startswith('\\\\?\\UNC\\'):
        text = '\\\\' + text[8:]
    elif text.startswith('\\\\?\\'):
        text = text[4:]
    return Path(os.path.normcase(os.path.abspath(text)))


def _roots_overlap(left, right):
    a, b = canonical_root(left), canonical_root(right)
    return a == b or a in b.parents or b in a.parents


def is_derived_index_path(relative):
    return (os.path.normcase(relative) == os.path.normcase(INDEX_STALE)
            or _layout_derived_index_path(relative))


def index_sync_warning(root, scope, exc):
    """Mark a derived index stale after an already committed business write."""
    try:
        s.atomic(s.path(root, INDEX_STALE), b'stale\n')
    except (OSError, ValueError):
        pass
    return f'{scope}索引同步失败，可运行 index rebuild：{exc}'


def same_file(left, right):
    if not s.is_file(right) or s.stat_path(left).st_size != s.stat_path(right).st_size:
        return False
    with s.open_file(left, 'rb') as a, s.open_file(right, 'rb') as b:
        while chunk := a.read(1024 * 1024):
            if chunk != b.read(len(chunk)):
                return False
    return True


def copy_file(source, destination):
    """Bounded memory; verify a transfer before publishing this one file."""
    stamp = s.stat_path(source)
    s.mkdir(destination.parent)
    temporary = destination.with_name(f'.tmp.{s.uid()}.part')
    try:
        with s.open_file(source, 'rb') as src, s.open_file(temporary, 'xb') as dst:
            shutil.copyfileobj(src, dst)
        after = s.stat_path(source)
        if (stamp.st_size, stamp.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or not same_file(source, temporary):
            raise s.Conflict('source changed or copy differs: ' + str(source))
        s.replace(temporary, destination)
    finally:
        s.unlink(temporary, missing_ok=True)


def _source_root(source):
    source = Path(source).absolute()
    if not s.is_dir(source):
        raise FileNotFoundError('source directory does not exist: ' + str(source))
    s.path(source, '')
    if s.exists(source / '.copying'):
        raise ValueError('incomplete copy cannot be consumed: ' + str(source))
    return source


def excluded_copy_file(relative):
    return (
        relative in ('.save.lock', '.snapshot.json', '.finished')
        or relative.startswith('.finished/')
        or is_derived_index_path(relative)
    )


def _walk_tree(root, *, exclude=None):
    def walk(relative):
        directory = s.path(root, relative.as_posix())
        with s.scandir(directory) as scan:
            entries = sorted(scan, key=lambda entry: entry.name)
        directories = []
        filenames = []
        for entry in entries:
            child_relative = (relative / entry.name).as_posix()
            if exclude is not None and exclude(child_relative):
                continue
            s.path(root, child_relative)
            if entry.is_dir(follow_symlinks=False):
                directories.append(entry.name)
            else:
                filenames.append(entry.name)
        yield relative, directories, filenames
        for name in directories:
            yield from walk(relative / name)
    yield from walk(Path())


def is_complete_snapshot(descriptor):
    return descriptor == SNAPSHOT or (
        isinstance(descriptor, dict)
        and descriptor.get('format') == _SNAPSHOT_FORMAT
        and descriptor.get('complete') is True
        and isinstance(descriptor.get('manifest'), list)
    )


def _fingerprint(file):
    digest = hashlib.sha256()
    size = 0
    with s.open_file(file, 'rb') as handle:
        while chunk := handle.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _manifest_entry(payload, relative):
    size, sha256 = _fingerprint(s.path(payload, relative))
    return {'path': relative, 'size': size, 'sha256': sha256}


def _manifest_index(descriptor):
    entries = descriptor.get('manifest')
    if not isinstance(entries, list):
        raise ValueError('snapshot file manifest required')
    manifest = {}
    for row in entries:
        if not isinstance(row, dict):
            raise ValueError('invalid snapshot manifest entry')
        relative, size, sha256 = (row.get(key) for key in ('path', 'size', 'sha256'))
        if (not isinstance(relative, str) or not relative or relative in manifest
                or type(size) is not int or size < 0
                or not isinstance(sha256, str) or not re.fullmatch('[0-9a-f]{64}', sha256)):
            raise ValueError('invalid snapshot manifest entry: ' + str(relative))
        manifest[relative] = (size, sha256)
    return manifest


def _verify_manifest(payload, files, manifest, label):
    actual = set(files)
    if actual != manifest.keys():
        different = sorted(actual.symmetric_difference(manifest))
        raise ValueError(f'{label} payload incomplete or unexpected files: {different}')
    for relative, expected in manifest.items():
        if _fingerprint(s.path(payload, relative)) != expected:
            raise ValueError(f'{label} payload size or sha256 mismatch: {relative}')


def _direct_children(root, relative):
    relative = Path(relative)
    directory = s.path(root, relative.as_posix())
    if not s.exists(directory):
        return []
    entries = sorted(s.iterdir(directory), key=lambda entry: entry.name)
    return [s.path(root, (relative / entry.name).as_posix()) for entry in entries]


direct_children = _direct_children


def _source_records(payload, files):
    rows = []
    index = '来源/来源关系.json'
    if index in files:
        rows.extend(s.read_json(payload / index))
    for relative in files:
        parts = Path(relative).parts
        if len(parts) == 4 and parts[:2] == ('来源', '关系') and parts[-1].endswith('.json'):
            rows.append(s.read_json(payload / relative))
    return rows


def _require_finished_saves(root):
    for name in ('.pending', '.preparing'):
        folder = s.path(root, name)
        if s.exists(folder) and s.iterdir(folder):
            raise ValueError('unfinished save; run resume first')


def _ready(root):
    _require_finished_saves(root)
    if s.conflicts(root) or s.exists(s.path(root, '.restoring')):
        raise ValueError('resolve unfinished save/restore before backup')


assert_ready = _ready


def _baseline_roots(root):
    from . import migration
    from .source_workspaces import catalog
    prefixes = {''}
    for folder in _direct_children(root, '迁入'):
        p = s.path(root, (folder.relative_to(root) / '迁入.json').as_posix())
        if not s.is_file(p):
            continue
        row = s.read_json(p)
        if row.get('mode') == 'in-place':
            prefixes.add(row['source_prefix'])
    return sorted({(Path(prefix) / name).as_posix() for prefix in prefixes for name in migration.ROOTS
                   if s.is_dir(s.path(root, str(Path(prefix) / name)))}
                  | {row['data_path'] for row in catalog(root)})


def extract_application_report_refs(root, relative, *, record=None):
    """Yield report paths from current and historical application records."""
    member = Path(relative)
    parts = member.parts
    if (len(parts) < 3 or parts[0] != '业务记录' or member.suffix != '.json'
            or not (len(parts) == 3 and member.name == '当前.json'
                    or len(parts) >= 4 and parts[2] == '历史')):
        return
    if record is None:
        record = s.read_json(s.path(root, relative))
    if isinstance(record, dict) and record.get('kind') == 'application':
        from . import records
        for report in records.application_report_paths(record):
            yield s.path(root, report).relative_to(root).as_posix()


def _references(value):
    if isinstance(value, dict):
        if value.get('kind') == 'source' and 'path' in value:
            yield value['path']
        if value.get('jd_source') == 'root-original' and value.get('jd'):
            yield value['jd']
        for child in value.values():
            yield from _references(child)
    elif isinstance(value, list):
        for child in value:
            yield from _references(child)


def checkpoint(root, destination):
    """Save current workflow state; historical originals stay in a named baseline."""
    root = _source_root(root)
    destination = Path(destination).absolute()
    s.path(destination, '')
    if _roots_overlap(root, destination):
        raise ValueError('checkpoint and data roots must be disjoint')
    if s.exists(destination):
        raise FileExistsError(destination)
    with s.lock(root):
        _ready(root)
        from .source_workspaces import catalog, baseline_missing
        origins = catalog(root)
        registered = {s.path(root, row['data_path']) for row in origins}
        for folder in _direct_children(root, '来源保存'):
            data = s.path(root, (folder.relative_to(root) / 'data').as_posix())
            if s.is_dir(data) and data not in registered:
                raise ValueError('unfinished preserved source; retry its workspace merge before checkpoint: ' + str(data))
        missing = [name for row in origins for name in baseline_missing(root, row)]
        if missing:
            raise ValueError('required historical baseline missing; affected paths: ' + str(missing))
        baselines = _baseline_roots(root)
        excluded = [s.path(root, p) for p in baselines]
        files = []
        refs = set()
        app_reports = set()
        # Prune original directories: a checkpoint does not scan/copy 65GiB.
        for relative_folder, names, filenames in _walk_tree(root, exclude=excluded_copy_file):
            folder = root / relative_folder
            # Failed source-copy staging is diagnostic, never admitted history
            # or new workflow state to duplicate into a scoped checkpoint.
            names[:] = [name for name in names if folder / name not in excluded
                        and not (len(folder.relative_to(root).parts) == 2
                                 and folder.relative_to(root).parts[0] == '来源保存'
                                 and name.startswith('.data.copy-'))]
            for name in filenames:
                relative = (relative_folder / name).as_posix()
                p = s.path(root, relative)
                files.append(relative)
                if p.suffix == '.json' and not p.is_relative_to(root / '来源'):
                    obj = s.read_json(p)
                    refs.update(_references(obj))
                    app_reports.update(extract_application_report_refs(root, relative, record=obj))
        captured = []
        app_reports = {relative for relative in app_reports if not is_derived_index_path(relative)}
        for relative in sorted(app_reports):
            p = s.path(root, relative)
            if not s.is_file(p):
                raise FileNotFoundError('required application report missing: ' + relative)
            if any(p.is_relative_to(base) for base in excluded):
                captured.append(relative)
        for relative in sorted(refs):
            if is_derived_index_path(relative):
                continue
            p = s.path(root, relative)
            if any(p.is_relative_to(base) for base in excluded):
                if not s.is_file(p):
                    raise FileNotFoundError('required source missing: ' + relative)
                captured.append(relative)
        staging = destination.with_name('.' + destination.name + '.checkpoint-' + s.uid())
        s.mkdir(staging, exist_ok=False)
        s.atomic(staging / '.copying', b'checkpoint not published\n')
        manifest = []
        payload = staging / 'data'
        try:
            s.mkdir(payload)
            for relative in sorted(set(files + captured)):
                source = s.path(root, relative)
                copy_file(source, s.path(payload, relative))
                manifest.append(_manifest_entry(payload, relative))
            descriptor = {'format': _CHECKPOINT_FORMAT, 'complete': True,
                          'excludes_derived_indexes': True,
                          'baseline_roots': baselines, 'captured_sources': sorted(set(captured)),
                          'application_reports': sorted(app_reports),
                          'coverage': 'saved workflow state and cited originals; remaining historical originals require the existing baseline',
                          'files': len(manifest), 'bytes': sum(row['size'] for row in manifest),
                          'manifest': manifest}
            s.atomic(staging / '.checkpoint.json', s.json_bytes(descriptor))
            s.unlink(staging / '.copying')
            s.replace(staging, destination)
        except (OSError, ValueError) as exc:
            exc.add_note('incomplete checkpoint retained at ' + str(staging))
            raise
    return {'root': str(destination), **descriptor}


def restore_checkpoint(snapshot, root):
    from . import legacy
    from .source_workspaces import catalog, baseline_missing
    snapshot = _source_root(snapshot)
    descriptor = s.read_json(snapshot / '.checkpoint.json')
    if (descriptor.get('format') not in ('resume-workflow-checkpoint/1', _CHECKPOINT_FORMAT)
            or descriptor.get('complete') is not True):
        raise ValueError('completed checkpoint required')
    root = Path(root).absolute()
    s.path(root, '')
    if _roots_overlap(root, snapshot):
        raise ValueError('checkpoint and data roots must be disjoint')
    payload = snapshot / 'data'
    manifest = _manifest_index(descriptor) if descriptor['format'] == _CHECKPOINT_FORMAT else None
    excludes_derived = descriptor.get('excludes_derived_indexes') is True
    all_files = sorted((relative / name).as_posix()
                       for relative, _, filenames in _walk_tree(
                           payload, exclude=is_derived_index_path if excludes_derived else None
                       ) for name in filenames)
    business_files = [relative for relative in all_files if not is_derived_index_path(relative)]
    if manifest is not None:
        _verify_manifest(payload, business_files, manifest, 'checkpoint')
        sizes = {relative: manifest[relative][0] for relative in business_files}
        verification_scope = 'manifest-sha256'
    else:
        sizes = {relative: s.stat_path(s.path(payload, relative)).st_size for relative in business_files}
        total = sum(sizes.values())
        matches = (len(sizes), total) == (descriptor['files'], descriptor['bytes'])
        if not matches and not excludes_derived and len(all_files) == descriptor['files']:
            # Older descriptors counted the indexes in the original totals.
            index_bytes = sum(
                s.stat_path(s.path(payload, relative)).st_size for relative in all_files if relative not in sizes
            )
            matches = total + index_bytes == descriptor['bytes']
        if not matches:
            raise ValueError('checkpoint payload incomplete; retain current data')
        verification_scope = 'file-count-and-size'
    missing = [relative for relative in descriptor['baseline_roots'] if not s.is_dir(s.path(root, relative))]
    for row in catalog(payload):
        missing.extend(baseline_missing(root, row))
    for row in _source_records(payload, sizes):
        if row.get('mode') == 'in-place' and not legacy.runtime_path(Path(row['path'])):
            relative = row['path']
            if is_derived_index_path(relative):
                continue
            if not s.is_file(s.path(root, relative)) and not s.is_file(s.path(payload, relative)):
                missing.append(relative)
    declared_reports = set(descriptor.get('application_reports', []))
    for relative in sizes:
        declared_reports.update(extract_application_report_refs(payload, relative))
    for relative in sorted(declared_reports):
        if is_derived_index_path(relative):
            continue
        if not s.is_file(s.path(payload, relative)) and not s.is_file(s.path(root, relative)):
            missing.append(relative)
    missing = [relative for relative in missing if not is_derived_index_path(relative)]
    if missing:
        raise ValueError('required historical baseline missing; affected paths: ' + str(missing))
    with s.lock(root):
        marker = s.path(root, '.restoring')
        if s.exists(marker) and s.read_json(marker)['snapshot'] != str(snapshot):
            raise ValueError('finish the existing checkpoint restore first')
        _require_finished_saves(root)
        if s.conflicts(root):
            raise ValueError('resolve unfinished save conflicts before restoring')
        # Preflight all collisions before modifying saved data or baseline files.
        conflicts = []
        missing_files = []
        for relative, size in sizes.items():
            destination = s.path(root, relative)
            if not s.exists(destination):
                missing_files.append((relative, size))
            elif manifest is not None:
                if not s.is_file(destination) or _fingerprint(destination) != manifest[relative]:
                    conflicts.append(relative)
            elif not same_file(s.path(payload, relative), destination):
                conflicts.append(relative)
        if conflicts:
            raise s.Conflict('restore would overwrite current data/baseline: ' + str(conflicts))
        s.atomic(marker, s.json_bytes({'snapshot': str(snapshot), 'state': 'restoring'}))
        restored = 0
        for batch in s.chunk_paths(missing_files):
            to_write = {}
            for relative in batch:
                size = sizes[relative]
                with s.open_file(s.path(payload, relative), 'rb') as source:
                    to_write[relative] = source.read(size + 1)
                if len(to_write[relative]) != size:
                    raise s.Conflict('checkpoint file size changed during restore: ' + relative)
                if manifest is not None and hashlib.sha256(to_write[relative]).hexdigest() != manifest[relative][1]:
                    raise s.Conflict('checkpoint file sha256 changed during restore: ' + relative)
            expected_none = dict.fromkeys(batch)
            restored += s.commit_chunked(root, to_write, expected=expected_none)['files']
            to_write.clear()
        if s.exists(s.path(root, '索引/workspace.db')):
            s.atomic(s.path(root, INDEX_STALE), b'stale\n')
        s.unlink(marker)
    return {'root': str(root), 'restored_files': restored,
            'baseline_roots': descriptor['baseline_roots'], 'coverage': descriptor['coverage'],
            'verification_scope': verification_scope, 'status': 'restored'}


def _copy(source, destination, *, snapshot, expected_manifest=None):
    source = _source_root(source)
    destination = Path(destination).absolute()
    if _roots_overlap(source, destination):
        raise ValueError('backup/restore roots must be disjoint')
    s.path(destination, '')
    if s.exists(destination) and (not s.is_dir(destination) or s.iterdir(destination)):
        raise FileExistsError('empty destination required: ' + str(destination))
    staging = destination.with_name('.' + destination.name + '.copy-' + s.uid())
    s.mkdir(staging, exist_ok=False)
    s.atomic(staging / '.copying', b'copy not published\n')
    copied = []
    try:
        for relative_folder, _, filenames in _walk_tree(source, exclude=excluded_copy_file):
            s.mkdir(s.path(staging, relative_folder.as_posix()))
            for name in filenames:
                relative = (relative_folder / name).as_posix()
                copy_file(s.path(source, relative), s.path(staging, relative))
                copied.append(relative)
        if snapshot:
            manifest = [_manifest_entry(staging, relative) for relative in sorted(copied)]
            s.atomic(staging / '.snapshot.json', s.json_bytes({
                'format': _SNAPSHOT_FORMAT, 'complete': True, 'manifest': manifest,
            }))
        else:
            if expected_manifest is not None:
                _verify_manifest(staging, copied, expected_manifest, 'snapshot')
            state = s.resume(staging)
            if state['conflicts']:
                raise ValueError('snapshot contains unresolved partial saves')
        s.unlink(staging / '.copying')
        if s.exists(destination):
            # Reject a target that became nonempty during copying.
            s.rmdir(destination)
        s.replace(staging, destination)
    except (OSError, ValueError) as exc:
        exc.add_note('copy staging retained at ' + str(staging))
        raise
    return {'root': str(destination), 'files': len(copied)}


def backup(root, destination, *, lock_source=True):
    """Snapshot the source. Callers disabling locking must hold its write lock."""
    root = _source_root(root)
    with (s.lock(root) if lock_source else nullcontext()):
        _ready(root)
        return _copy(root, destination, snapshot=True)


def restore(snapshot, fresh_root):
    snapshot = Path(snapshot).absolute()
    if s.is_file(snapshot / '.checkpoint.json'):
        return restore_checkpoint(snapshot, fresh_root)
    snapshot = _source_root(snapshot)
    marker = snapshot / '.snapshot.json'
    descriptor = s.read_json(marker) if s.is_file(marker) else None
    if not is_complete_snapshot(descriptor):
        raise ValueError('completed workflow snapshot required: ' + str(snapshot))
    manifest = _manifest_index(descriptor) if descriptor['format'] == _SNAPSHOT_FORMAT else None
    result = _copy(snapshot, fresh_root, snapshot=False, expected_manifest=manifest)
    result['verification_scope'] = 'manifest-sha256' if manifest is not None else 'completion-marker'
    return result
