"""Local file transactions; recovery compares actual bytes, never release state."""
import errno
import json
import os
import shutil
import stat as stat_module
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

_EXTENDED_PATH_THRESHOLD = 248
_REPARSE_POINT = 1024
_CHUNK_SIZE = 100
_MAX_CHUNK_BYTES = 32 * 1024 * 1024

class Conflict(ValueError):
    """An observed external edit prevents overwriting a file."""

class WorkspaceBusyError(TimeoutError):
    pass

def uid():
    return uuid.uuid4().hex

def _needs_extended_path(p):
    return os.name == 'nt' and len(str(p)) >= _EXTENDED_PATH_THRESHOLD

def _extended_path(p):
    value = str(p)
    if value.startswith('\\\\?\\'):
        return value
    absolute = os.path.abspath(value)
    if absolute.startswith('\\\\'):
        return '\\\\?\\UNC\\' + absolute[2:]
    return '\\\\?\\' + absolute

def io_path(p):
    return _extended_path(p) if _needs_extended_path(p) else str(p)

_io_path = io_path

def stat_path(path, *, follow_symlinks=True):
    return os.stat(io_path(path), follow_symlinks=follow_symlinks)

def is_linked(metadata):
    return stat_module.S_ISLNK(metadata.st_mode) or bool(getattr(metadata, 'st_file_attributes', 0) & _REPARSE_POINT)

def is_file(path):
    try:
        return stat_module.S_ISREG(stat_path(path).st_mode)
    except FileNotFoundError:
        return False

def is_dir(path):
    try:
        return stat_module.S_ISDIR(stat_path(path).st_mode)
    except FileNotFoundError:
        return False

def exists(path):
    try:
        stat_path(path)
        return True
    except FileNotFoundError:
        return False

def scandir(path):
    return os.scandir(io_path(path))

def mkdir(p, *, parents=True, exist_ok=True):
    if parents:
        os.makedirs(io_path(p), exist_ok=exist_ok)
    else:
        try:
            os.mkdir(io_path(p))
        except FileExistsError:
            if not exist_ok or not is_dir(p):
                raise

def replace(src, dst):
    os.replace(io_path(src), io_path(dst))

def unlink(p, *, missing_ok=False):
    try:
        os.unlink(io_path(p))
    except FileNotFoundError:
        if not missing_ok:
            raise

def rmdir(p):
    os.rmdir(io_path(p))

def rmtree(p):
    # Even a short root can have descendants that require an extended path.
    shutil.rmtree(_extended_path(p) if os.name == 'nt' else p)

def iterdir(p):
    with scandir(p) as entries:
        return [Path(p) / entry.name for entry in entries]

def open_file(path, mode, **kwargs):
    return open(io_path(path), mode, **kwargs)

def read_bytes(path):
    with open_file(path, 'rb') as handle:
        return handle.read()

def read_text(path, encoding='utf-8'):
    with open_file(path, 'r', encoding=encoding) as handle:
        return handle.read()

def path(root, relative):
    root = Path(root).absolute()
    member = Path(relative)
    if member.anchor or '..' in member.parts or ':' in str(relative):
        raise ValueError('relative local path required: ' + str(relative))
    q = root / member
    current = root
    candidates = [*reversed(root.parents), root]
    for part in member.parts:
        current = current / part
        candidates.append(current)
    for candidate in candidates:
        try:
            metadata = os.lstat(io_path(candidate))
        except FileNotFoundError:
            continue
        if is_linked(metadata):
            raise ValueError('linked path forbidden: ' + str(candidate))
        if stat_module.S_ISREG(metadata.st_mode) and metadata.st_nlink != 1:
            raise ValueError('hard-linked file forbidden: ' + str(candidate))
    return q

def raw(p):
    return read_bytes(p) if exists(p) else None

def json_bytes(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + '\n').encode('utf8')

def read_json(p):
    try:
        return json.loads(read_text(p, encoding='utf-8-sig'))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f'{p}: JSON/UTF-8: {exc}') from exc

@contextmanager
def _staged_replacement(p, data):
    mkdir(p.parent)
    tmp = p.with_name(f'.tmp.{uid()}.part')
    try:
        with open_file(tmp, 'xb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        yield tmp
    finally:
        unlink(tmp, missing_ok=True)

def atomic(p, data):
    with _staged_replacement(p, data) as tmp:
        replace(tmp, p)

@contextmanager
def lock(root, timeout=3.0):
    root = Path(root)
    mkdir(root)
    p = path(root, '.save.lock')
    if os.name == 'nt':
        import msvcrt
    else:
        import fcntl
    with open_file(p, 'a+b') as f:
        deadline = time.monotonic() + timeout
        delay = 0.02
        while True:
            try:
                if os.name == 'nt':
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    time.sleep(min(delay, remaining))
                    if time.monotonic() < deadline:
                        delay = min(delay * 2, 0.2)
                        continue
                raise WorkspaceBusyError(f'workspace is busy (lock timeout after {timeout:.2f}s): {p}') from exc
            break
        try:
            if f.seek(0, os.SEEK_END) == 0:
                f.write(b'0')
                f.flush()
            yield
        finally:
            if os.name == 'nt':
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f, fcntl.LOCK_UN)

def prepare(root, changes, expected=None):
    """Caller holds lock. Preserve before/after bytes before any replacement."""
    pending = path(root, '.pending')
    if exists(pending) and iterdir(pending):
        raise ValueError('unfinished save; run resume first')
    targets = set(changes)
    for issue in conflicts(root):
        affected = targets.intersection(row['path'] for row in issue['rows'])
        if affected:
            raise Conflict('partial save requires explicit resolution: ' + issue['id'] + '; ' + ', '.join(sorted(affected)))
    if expected is not None:
        for rel, before in expected.items():
            if raw(path(root, rel)) != before:
                raise Conflict('external edit conflict: ' + rel)
    tx = path(root, '.preparing') / uid()
    mkdir(tx, exist_ok=False)
    rows = []
    try:
        for i, (rel, after) in enumerate(changes.items()):
            p = path(root, rel)
            before = raw(p)
            if expected is not None and rel in expected and before != expected[rel]:
                raise Conflict('external edit conflict: ' + rel)
            if before is not None:
                atomic(tx / f'{i}.before', before)
            row = {'path': rel, 'index': i, 'existed': before is not None}
            if after is None:
                row['delete'] = True
            else:
                atomic(tx / f'{i}.after', after)
            rows.append(row)
        atomic(tx / 'save.json', json_bytes(rows))
        mkdir(pending, parents=False)
        ready = pending / tx.name
        replace(tx, ready)
        return ready
    except (OSError, ValueError) as exc:
        # No target has been touched during preparation. Retain even the proposal
        # whose staging write failed, then retire this attempt instead of blocking.
        try:
            for i, (rel, data) in enumerate(changes.items()):
                if data is not None:
                    atomic(tx / 'proposed' / f'{i}.bin', data)
            planned = [{'path': rel, 'index': i, 'delete': data is None}
                       for i, (rel, data) in enumerate(changes.items())]
            _retire(root, tx, 'aborted-preparation', str(exc), planned)
        except (OSError, ValueError) as retire_exc:
            exc.add_note(f'could not retain failed preparation at {tx}: {retire_exc}')
        raise


def _retire(root, tx, state, reason, rows):
    identity = uid()
    relative = f'历史/保存冲突/{identity}'
    result = {
        'id': identity,
        'path': relative,
        'transaction': tx.name,
        'state': state,
        'reason': reason,
        'rows': rows,
        'transaction_completed': False,
    }
    atomic(tx / 'result.json', json_bytes(result))
    destination = path(root, relative)
    mkdir(destination.parent)
    replace(tx, destination)
    return result


def _retire_conflict(root, tx, rows, message):
    observations = []
    for row in rows:
        i = row['index']
        current = raw(path(root, row['path']))
        before = read_bytes(tx / f'{i}.before') if row['existed'] else None
        after = None if row.get('delete') else read_bytes(tx / f'{i}.after')
        if current == before:
            state = 'before'
        elif current == after:
            state = 'applied'
        else:
            state = 'external-edit'
        if current is not None:
            atomic(tx / f'{i}.current', current)
        observations.append({**row, 'observed': state, 'current_exists': current is not None})
    partial = any(row['observed'] == 'applied' for row in observations)
    result = _retire(root, tx, 'partial-conflict' if partial else 'aborted-conflict', message, observations)
    raise Conflict(message + '; retained at ' + result['path'])


def conflicts(root):
    """Only unresolved partial applications hold their own target paths."""
    folder = path(root, '历史/保存冲突')
    if not is_dir(folder):
        return []
    results = (child / 'result.json' for child in iterdir(folder) if is_dir(child))
    rows = [read_json(result) for result in results if exists(result)]
    return [row for row in rows if row['state'] == 'partial-conflict']


def resolve_conflict(root, identity, decision):
    if decision != 'keep-current':
        raise ValueError('explicit keep-current decision required; original transaction is not completed')
    with lock(root):
        relative = f'历史/保存冲突/{identity}'
        folder = path(root, relative)
        result = read_json(folder / 'result.json')
        if result['state'] != 'partial-conflict':
            raise ValueError('only unresolved partial saves require this decision')
        for row in result['rows']:
            current = raw(path(root, row['path']))
            if current is not None:
                atomic(folder / 'resolution' / f'{row["index"]}.current', current)
        result['state'] = 'resolved-keep-current'
        result['transaction_completed'] = False
        atomic(folder / 'result.json', json_bytes(result))
        return result

def finish(root, tx):
    rows = read_json(tx / 'save.json')
    for row in rows:
        i = row['index']
        p = path(root, row['path'])
        before = read_bytes(tx / f'{i}.before') if row['existed'] else None
        after = None if row.get('delete') else read_bytes(tx / f'{i}.after')
        if raw(p) not in (before, after):
            _retire_conflict(root, tx, rows, 'unfinished save conflict: ' + str(p))
    for row in rows:
        i = row['index']
        p = path(root, row['path'])
        before = read_bytes(tx / f'{i}.before') if row['existed'] else None
        after = None if row.get('delete') else read_bytes(tx / f'{i}.after')
        current = raw(p)
        if current == after:
            continue
        if current != before:
            _retire_conflict(root, tx, rows, 'external edit conflict: ' + str(p))
        if after is None:
            unlink(p)
            continue
        with _staged_replacement(p, after) as tmp:
            if raw(p) == before:
                replace(tmp, p)
                continue
        _retire_conflict(root, tx, rows, 'external edit conflict: ' + str(p))
    finished = path(root, '.finished')
    mkdir(finished)
    done_tx = finished / tx.name
    replace(tx, done_tx)
    rmtree(done_tx)

def commit(root, changes, expected=None):
    finish(root, prepare(root, changes, expected))

def chunk_paths(sizes, *, chunk_size=_CHUNK_SIZE, max_bytes=_MAX_CHUNK_BYTES):
    """Group (path, size) pairs without reading any payloads."""
    if chunk_size < 1 or max_bytes < 0:
        raise ValueError('chunk_size must be positive and max_bytes must be nonnegative')
    batch = []
    batch_bytes = 0
    for relative, size in sizes:
        if batch and (len(batch) >= chunk_size or batch_bytes + size > max_bytes):
            yield batch
            batch = []
            batch_bytes = 0
        batch.append(relative)
        batch_bytes += size
    if batch:
        yield batch

_chunk_paths = chunk_paths

def commit_chunked(root, changes, *, expected=None, chunk_size=_CHUNK_SIZE, max_bytes=_MAX_CHUNK_BYTES):
    """Caller holds lock. Each batch commits independently."""
    sizes = {relative: len(data) for relative, data in changes.items()}
    extra_expected = None if expected is None else {
        relative: value for relative, value in expected.items() if relative not in changes
    }
    chunks = 0
    for batch in chunk_paths(sizes.items(), chunk_size=chunk_size, max_bytes=max_bytes):
        chunk_changes = {relative: changes[relative] for relative in batch}
        if expected is None:
            chunk_expected = None
        else:
            chunk_expected = dict(extra_expected)
            for relative in batch:
                if relative in expected:
                    chunk_expected[relative] = expected[relative]
        commit(root, chunk_changes, chunk_expected)
        chunks += 1
    return {'chunks': chunks, 'files': len(changes), 'bytes': sum(sizes.values())}

def resume(root):
    with lock(root):
        pending = path(root, '.pending')
        recovered = []
        aborted = []
        preparing = path(root, '.preparing')
        finished = path(root, '.finished')
        if exists(finished):
            for tx in iterdir(finished):
                rmtree(tx)
        if exists(preparing):
            for tx in iterdir(preparing):
                aborted.append(_retire(root, tx, 'aborted-preparation', 'preparation never entered application queue', []))
        if exists(pending):
            for tx in iterdir(pending):
                if not exists(tx / 'save.json'):
                    aborted.append(_retire(root, tx, 'aborted-preparation', 'incomplete preparation; no application header', []))
                    continue
                finish(root, tx)
                recovered.append(tx.name)
        unresolved = conflicts(root)
        return {'recovered': recovered, 'aborted': aborted, 'conflicts': unresolved, 'status': 'conflict' if unresolved else 'ready'}
