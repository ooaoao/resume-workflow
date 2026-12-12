"""Rebuildable SQLite index over the workspace's current Markdown and JSON files."""

import json
import re
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter, sleep

from . import storage as s


SCHEMA_VERSION = '2'
STALE_MARKER_REL = '索引/.index-stale'
_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    rel_dir TEXT NOT NULL,
    json_rel TEXT NOT NULL,
    jd_rel TEXT,
    company TEXT,
    title TEXT,
    batch TEXT,
    cohort TEXT,
    batch_status TEXT,
    locations TEXT,
    jd_status TEXT NOT NULL,
    missing_fields_json TEXT,
    availability TEXT NOT NULL,
    eligibility TEXT NOT NULL,
    has_custom_notes INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL,
    file_size INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company);
CREATE INDEX IF NOT EXISTS idx_jobs_batch ON jobs(batch);
CREATE INDEX IF NOT EXISTS idx_jobs_jd_status ON jobs(jd_status);
CREATE INDEX IF NOT EXISTS idx_jobs_availability ON jobs(availability);
CREATE VIRTUAL TABLE IF NOT EXISTS jobs_fts USING fts5(
    id UNINDEXED, company, title, locations, jd_text, tokenize='trigram'
);
CREATE TABLE IF NOT EXISTS screening_gates (
    case_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    event_id TEXT NOT NULL,
    basis TEXT,
    gate TEXT,
    coverage TEXT,
    logic_result TEXT,
    is_selected INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (case_id, job_id, stage)
);
CREATE INDEX IF NOT EXISTS idx_gates_job ON screening_gates(job_id);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    job_id TEXT,
    purpose TEXT,
    author TEXT,
    current_revision TEXT,
    delivered_count INTEGER NOT NULL DEFAULT 0,
    latest_pdf_rel TEXT,
    mtime_ns INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_job ON tasks(job_id);
CREATE TABLE IF NOT EXISTS deliveries (
    task_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    reg_rel TEXT NOT NULL,
    pdf_rel TEXT,
    state TEXT,
    PRIMARY KEY (task_id, revision)
);
CREATE TABLE IF NOT EXISTS legacy_sources (
    identity TEXT PRIMARY KEY,
    legacy_id TEXT,
    role TEXT,
    mode TEXT,
    rel_path TEXT,
    original TEXT,
    relation_rel TEXT,
    state TEXT
);
CREATE INDEX IF NOT EXISTS idx_legacy_sources_legacy_id ON legacy_sources(legacy_id);
CREATE INDEX IF NOT EXISTS idx_legacy_sources_path ON legacy_sources(rel_path);
CREATE TABLE IF NOT EXISTS legacy_records (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    actor TEXT,
    recorded_at TEXT,
    job_id TEXT,
    task_id TEXT,
    state TEXT,
    company TEXT,
    job_title TEXT,
    platform TEXT,
    mtime_ns INTEGER NOT NULL,
    file_size INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_legacy_records_kind ON legacy_records(kind);
CREATE INDEX IF NOT EXISTS idx_legacy_records_job ON legacy_records(job_id);
"""
_DATA_TABLES = ('jobs', 'jobs_fts', 'screening_gates', 'tasks', 'deliveries', 'legacy_sources', 'legacy_records')
_META_KEYS = ('schema_version', 'built_at', 'data_root')
_SET_META = 'INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)'
_JOB_FILES = 'job-files:'
_JOB_SUMMARY_VERSION = ('job-summary-version', '2')
_TASK_SIZE = 'task-size:'
_DEFERRED_SOURCE_INDEX = ContextVar('deferred_source_index', default=None)
_SCHEMA_STATEMENTS = tuple(_SCHEMA.strip().rstrip(';').split(';'))
_SCHEMA_OBJECTS = {
    re.search(r'IF NOT EXISTS (\w+)', statement)[1]: statement.strip().replace('IF NOT EXISTS ', '')
    for statement in _SCHEMA_STATEMENTS
}


def db_path(root) -> Path:
    return s.path(root, '索引/workspace.db')


def mark_stale(root, reason='stale'):
    """Persist an invalidation when committed files could not be indexed."""
    s.atomic(s.path(root, STALE_MARKER_REL), (reason + '\n').encode('utf-8'))


def _enable_wal(conn):
    deadline = perf_counter() + 5
    while True:
        try:
            conn.execute('PRAGMA journal_mode=WAL').fetchone()
            return
        except sqlite3.OperationalError as exc:
            code = getattr(exc, 'sqlite_errorcode', 0) & 0xff
            remaining = deadline - perf_counter()
            if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or remaining <= 0:
                raise
            # Changing the journal mode on a new DB can return BUSY immediately.
            sleep(min(0.02, remaining))


@contextmanager
def _connection(path, *, mode='ro', immutable=None):
    if mode == 'ro' and immutable is None:
        immutable = (not _has_active_wal(path)
                     or not s.is_file(s.path(path.parent, path.name + '-shm')))
    uri = f'{path.as_uri()}?mode={mode}'
    if immutable:
        uri += '&immutable=1'
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout=5000')
        if mode == 'ro':
            conn.execute('PRAGMA query_only=ON')
        else:
            conn.execute('PRAGMA synchronous=NORMAL')
            conn.execute('PRAGMA foreign_keys=OFF')
            _enable_wal(conn)
        yield conn
    finally:
        conn.close()


def _has_active_wal(path):
    wal = _file_stamp(s.path(path.parent, path.name + '-wal'))
    return wal is not None and wal[1] > 0


def _catalog(conn):
    return dict(conn.execute('SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL'))


def _meta(conn):
    return dict(conn.execute("SELECT key, value FROM meta WHERE key IN ('schema_version', 'built_at', 'data_root')"))


def _normalized_sql(sql):
    return re.sub(r'\s+', '', sql).casefold()


def _schema_matches(meta, catalog, root):
    return (
        all(meta.get(key) for key in _META_KEYS)
        and meta['schema_version'] == SCHEMA_VERSION
        and meta['data_root'] == str(root)
        and all(
            catalog.get(name) == ddl or _normalized_sql(catalog.get(name, '')) == _normalized_sql(ddl)
            for name, ddl in _SCHEMA_OBJECTS.items()
        )
    )


def _has_current_schema(conn, root):
    catalog = _catalog(conn)
    if 'meta' not in catalog or _normalized_sql(catalog['meta']) != _normalized_sql(_SCHEMA_OBJECTS['meta']):
        return False
    return _schema_matches(_meta(conn), catalog, root)


def _write_meta(conn, root, built_at):
    conn.executemany(_SET_META, zip(_META_KEYS, (SCHEMA_VERSION, built_at, str(root))))


def _timestamp():
    return datetime.now(timezone.utc).isoformat()


def _counts(conn):
    return {table: conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in _DATA_TABLES}


def _is_corrupt(exc):
    code = getattr(exc, 'sqlite_errorcode', 0)
    return code & 0xff in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _remove_corrupt_db(root):
    for suffix in ('', '-wal', '-shm'):
        s.unlink(s.path(root, '索引/workspace.db' + suffix), missing_ok=True)


@contextmanager
def _writer(root, *, full=False, rebuild_from_files=False):
    path = db_path(root)
    s.mkdir(path.parent)
    for attempt in range(2):
        yielded = False
        try:
            with _connection(path, mode='rwc') as conn, conn:
                conn.execute('BEGIN IMMEDIATE')
                if full or not _has_current_schema(conn, root):
                    for table in (*_DATA_TABLES, 'meta'):
                        conn.execute(f'DROP TABLE IF EXISTS {table}')
                    # executescript would commit before the schema and data are ready.
                    for statement in _SCHEMA_STATEMENTS:
                        conn.execute(statement)
                    _write_meta(conn, root, _timestamp())
                    if not rebuild_from_files:
                        _sync_files(conn, root)
                yielded = True
                yield conn
                return
        except sqlite3.DatabaseError as exc:
            # A context manager cannot replay a caller's writes after yield.
            # Rebuild handles corruption reported during a scan separately.
            if attempt or yielded or not _is_corrupt(exc):
                raise
            _remove_corrupt_db(root)


def ensure_index(root) -> Path:
    root = Path(root).absolute()
    path = db_path(root)
    if not s.exists(s.path(root, STALE_MARKER_REL)) and s.is_file(path):
        try:
            with _connection(path) as conn:
                conn.execute('BEGIN')
                if (_has_current_schema(conn, root)
                        and conn.execute('PRAGMA quick_check(1)').fetchone()[0] == 'ok'):
                    return path
        except sqlite3.DatabaseError as exc:
            if not _is_corrupt(exc) and s.is_file(path):
                raise
    rebuild(root, full=True)
    return path


def index_status(root) -> dict:
    root = Path(root).absolute()
    path = db_path(root)
    stamp = _file_stamp(path) if s.is_file(path) else None
    if stamp is None:
        return {'exists': False, 'db_path': str(path), 'stale': True, 'size_bytes': 0, 'meta': {}, 'counts': {}}

    status = {'exists': True, 'db_path': str(path), 'stale': True,
              'size_bytes': stamp[1], 'meta': {}, 'counts': {}}
    try:
        active_wal = _has_active_wal(path)
        with _connection(path, mode='ro', immutable=True) as conn:
            conn.execute('BEGIN')
            catalog = _catalog(conn)
            if 'meta' in catalog:
                status['meta'] = _meta(conn)
            for table in _DATA_TABLES:
                if table in catalog:
                    status['counts'][table] = conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
            status['stale'] = (active_wal or _has_active_wal(path)
                               or s.exists(s.path(root, STALE_MARKER_REL))
                               or not _schema_matches(status['meta'], catalog, root))
    except sqlite3.DatabaseError as exc:
        status['error'] = str(exc)
    return status


def _relative(value):
    return str(value).replace('\\', '/') if value else None


def _file_stamp(path):
    try:
        stat = s.stat_path(path)
    except FileNotFoundError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def _optional_stamp(root, relative):
    if not relative:
        return None
    try:
        path = s.path(root, relative)
        return _file_stamp(path) if s.is_file(path) else None
    except (OSError, ValueError):
        return None


def _optional_text(root, relative):
    if not relative:
        return ''
    try:
        path = s.path(root, relative)
        return s.read_text(path, encoding='utf-8-sig') if s.is_file(path) else ''
    except (OSError, UnicodeError, ValueError):
        return ''


def _custom_notes(root, notes_rel):
    return int(_optional_text(root, notes_rel).strip() not in ('', '# Notes'))


def _files(root, pattern):
    for file in sorted(root.glob(pattern)):
        path = s.path(root, file.relative_to(root))
        if s.is_file(path):
            yield path


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _memo(conn, prefix):
    return {key[len(prefix):]: value for key, value in conn.execute(
        'SELECT key, value FROM meta WHERE key GLOB ?', (prefix + '*',))}


_JOB_UPSERT = """
INSERT INTO jobs (
    id, rel_dir, json_rel, jd_rel, company, title, batch, cohort, batch_status, locations,
    jd_status, missing_fields_json, availability, eligibility, has_custom_notes, mtime_ns, file_size
) VALUES (
    :id, :rel_dir, :json_rel, :jd_rel, :company, :title, :batch, :cohort, :batch_status, :locations,
    :jd_status, :missing_fields_json, :availability, :eligibility, :has_custom_notes, :mtime_ns, :file_size
)
ON CONFLICT(id) DO UPDATE SET
    rel_dir=excluded.rel_dir, json_rel=excluded.json_rel, jd_rel=excluded.jd_rel,
    company=excluded.company, title=excluded.title, batch=excluded.batch,
    cohort=excluded.cohort, batch_status=excluded.batch_status, locations=excluded.locations,
    jd_status=excluded.jd_status, missing_fields_json=excluded.missing_fields_json,
    availability=excluded.availability, eligibility=excluded.eligibility,
    has_custom_notes=excluded.has_custom_notes, mtime_ns=excluded.mtime_ns, file_size=excluded.file_size
RETURNING rowid
"""


def _job_columns(job, rel_dir, json_rel, mtime_ns, file_size):
    from . import jobs

    legacy = job.get('legacy') or {}
    summary = jobs.extract_job_summary_fields(job)
    # Bucketed jobs may have no explicit batch in older metadata.
    parts = rel_dir.split('/')
    bucket = parts[2] if len(parts) == 4 and parts[:2] == ['岗位', '批次'] else None
    locations = summary['locations']
    return {
        'id': job['id'], 'rel_dir': rel_dir, 'json_rel': json_rel,
        'jd_rel': _relative(job.get('jd_rel', job.get('jd'))),
        'company': summary['company'],
        'title': summary['title'],
        'batch': job.get('batch') or legacy.get('batch') or (legacy.get('ingest') or {}).get('source_package') or bucket,
        'cohort': job.get('cohort') or legacy.get('cohort') or legacy.get('cohort_year'),
        'batch_status': job.get('batch_status') or legacy.get('batch_status') or legacy.get('campaign_status'),
        'locations': _json(locations) if locations is not None else None,
        'jd_status': jobs.effective_jd_status(job),
        'missing_fields_json': _json(jobs.job_missing_fields(job)),
        'availability': job.get('availability') or 'UNKNOWN',
        'eligibility': job.get('eligibility') or 'UNKNOWN',
        'mtime_ns': mtime_ns, 'file_size': file_size,
    }


def _replace_fts(conn, rowid, row, jd_text):
    locations = json.loads(row['locations']) if row['locations'] is not None else None
    if isinstance(locations, list):
        locations = '、'.join(locations)
    # Sharing the jobs rowid avoids scanning the unindexed FTS id on each write.
    conn.execute('DELETE FROM jobs_fts WHERE rowid=?', (rowid,))
    conn.execute('INSERT INTO jobs_fts (rowid, id, company, title, locations, jd_text) VALUES (?, ?, ?, ?, ?, ?)',
                 (rowid, row['id'], row['company'], row['title'], locations or '', jd_text))


def _store_job(conn, row, jd_text):
    rowid = conn.execute(_JOB_UPSERT, row).fetchone()[0]
    _replace_fts(conn, rowid, row, jd_text)


def _upsert_job(conn, root, job_row, *, rel_dir, json_rel, jd_text=None, mtime_ns=None,
                file_size=None, has_custom_notes=None):
    rel_dir, json_rel = _relative(rel_dir), _relative(json_rel)
    if mtime_ns is None or file_size is None:
        found_mtime, found_size = _file_stamp(s.path(root, json_rel)) or (0, 0)
        mtime_ns = found_mtime if mtime_ns is None else mtime_ns
        file_size = found_size if file_size is None else file_size
    row = _job_columns(job_row, rel_dir, json_rel, mtime_ns, file_size)
    notes_rel = f'{rel_dir}/备注.md'
    row['has_custom_notes'] = (_custom_notes(root, notes_rel) if has_custom_notes is None
                               else int(bool(has_custom_notes)))
    _store_job(conn, row, _optional_text(root, row['jd_rel']) if jd_text is None else jd_text)
    # A caller's summary is not proof that it came from the current source files.
    conn.execute('DELETE FROM meta WHERE key=?', (_JOB_FILES + row['id'],))


def upsert_job(root, job_row, *, rel_dir, json_rel, jd_text=None, mtime_ns=None,
               file_size=None, has_custom_notes=None):
    root = Path(root).absolute()
    with _writer(root) as conn:
        _upsert_job(conn, root, job_row, rel_dir=rel_dir, json_rel=json_rel, jd_text=jd_text,
                    mtime_ns=mtime_ns, file_size=file_size, has_custom_notes=has_custom_notes)


def upsert_jobs_batch(root, items):
    """Apply job writes together using mappings with job_row and kwargs, or (job_row, kwargs) pairs."""
    root = Path(root).absolute()
    with _writer(root) as conn:
        for item in items:
            if isinstance(item, tuple):
                job_row, kwargs = item
            else:
                kwargs = dict(item)
                job_row = kwargs.pop('job_row')
            _upsert_job(conn, root, job_row, **kwargs)


def _sync_jobs(conn, root):
    prior_rows = conn.execute('SELECT rowid, * FROM jobs').fetchall()
    existing = {row['json_rel']: row for row in prior_rows}
    known_ids = {row['id']: row['rowid'] for row in prior_rows}
    # New extraction rules invalidate cached job rows without changing the SQLite schema.
    version_key, version = _JOB_SUMMARY_VERSION
    current_summary = conn.execute('SELECT value FROM meta WHERE key=?', (version_key,)).fetchone()
    summary_up_to_date = current_summary is not None and current_summary[0] == version
    memo = _memo(conn, _JOB_FILES) if summary_up_to_date else {}
    seen = set()
    files = [
        *_files(root, '岗位/*/岗位.json'),
        *_files(root, '岗位/批次/*/*/岗位.json'),
    ]
    for file in files:
        json_rel = file.relative_to(root).as_posix()
        rel_dir = file.parent.relative_to(root).as_posix()
        mtime, size = _file_stamp(file)
        prior = existing.get(json_rel)
        unchanged = (prior is not None and prior['id'] in memo
                     and (prior['mtime_ns'], prior['file_size']) == (mtime, size))
        row = prior if unchanged else _job_columns(s.read_json(file), rel_dir, json_rel, mtime, size)
        identity = row['id']
        if identity in seen:
            raise ValueError(f'duplicate job ID {identity!r} at {json_rel}')
        seen.add(identity)

        notes_rel = f'{rel_dir}/备注.md'
        stamps = [list(stamp) if stamp is not None else None
                  for stamp in (_optional_stamp(root, row['jd_rel']), _optional_stamp(root, notes_rel))]
        signature = _json(stamps)
        if not unchanged:
            row['has_custom_notes'] = _custom_notes(root, notes_rel)
            _store_job(conn, row, _optional_text(root, row['jd_rel']))
        elif signature != memo[identity]:
            jd_before, notes_before = json.loads(memo[identity])
            if stamps[0] != jd_before:
                _replace_fts(conn, row['rowid'], row, _optional_text(root, row['jd_rel']))
            if stamps[1] != notes_before:
                conn.execute('UPDATE jobs SET has_custom_notes=? WHERE id=?',
                             (_custom_notes(root, notes_rel), identity))
        if signature != memo.get(identity):
            conn.execute(_SET_META, (_JOB_FILES + identity, signature))

    removed = known_ids.keys() - seen
    conn.executemany('DELETE FROM jobs_fts WHERE rowid=?', ((known_ids[key],) for key in removed))
    conn.executemany('DELETE FROM jobs WHERE id=?', ((key,) for key in removed))
    conn.executemany('DELETE FROM meta WHERE key=?', ((_JOB_FILES + key,) for key in removed))
    if not summary_up_to_date:
        conn.execute(_SET_META, _JOB_SUMMARY_VERSION)


_TASK_UPSERT = """
INSERT OR REPLACE INTO tasks (
    id, job_id, purpose, author, current_revision, delivered_count, latest_pdf_rel, mtime_ns
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""
_DELIVERY_UPSERT = """
INSERT OR REPLACE INTO deliveries (task_id, revision, reg_rel, pdf_rel, state) VALUES (?, ?, ?, ?, ?)
"""


def _store_task(conn, task, delivered_count, latest_pdf_rel, mtime_ns):
    conn.execute(_TASK_UPSERT, (
        task['id'], task.get('job_id'), task.get('purpose'), task.get('author'),
        task.get('current_revision'), delivered_count, _relative(latest_pdf_rel), mtime_ns,
    ))


def upsert_task(root, task_row, *, delivered_count=0, latest_pdf_rel=None, mtime_ns=None):
    from .tasks import task_path

    root = Path(root).absolute()
    stamp = _file_stamp(s.path(root, f'{task_path(task_row["id"])}/任务.json'))
    if mtime_ns is None:
        mtime_ns = stamp[0] if stamp else 0
    with _writer(root) as conn:
        _store_task(conn, task_row, delivered_count, latest_pdf_rel, mtime_ns)
        conn.execute('DELETE FROM meta WHERE key=?', (_TASK_SIZE + task_row['id'],))


def upsert_delivery(root, task_id, revision, reg_rel, pdf_rel=None, state=None):
    from .tasks import task_path

    root = Path(root).absolute()
    task_rel = task_path(task_id)
    delivery_dir = s.path(root, f'交付/{task_id}')
    with _writer(root) as conn:
        registrations = list(_files(delivery_dir, '*/登记.json'))
        if registrations:
            conn.execute('DELETE FROM deliveries WHERE task_id=?', (task_id,))
            _store_deliveries(conn, root, registrations, task_id=task_id)
        else:
            conn.execute(_DELIVERY_UPSERT, (task_id, revision, _relative(reg_rel), _relative(pdf_rel), state))
        rows = conn.execute(
            'SELECT revision, reg_rel, pdf_rel FROM deliveries WHERE task_id=?', (task_id,)
        ).fetchall()
        candidates = []
        for row in rows:
            if row['pdf_rel']:
                stamp = _optional_stamp(root, row['reg_rel'])
                candidates.append((stamp[0] if stamp else 0, row['revision'], row['pdf_rel']))
        latest_pdf = max(candidates)[2] if candidates else None
        updated = conn.execute('UPDATE tasks SET delivered_count=?, latest_pdf_rel=? WHERE id=?',
                               (len(rows), latest_pdf, task_id))
        if not updated.rowcount:
            file = s.path(root, f'{task_rel}/任务.json')
            if s.is_file(file):
                mtime, size = _file_stamp(file)
                _store_task(conn, s.read_json(file), len(rows), latest_pdf, mtime)
                conn.execute(_SET_META, (_TASK_SIZE + task_id, str(size)))


def _store_deliveries(conn, root, registrations, *, task_id=None):
    stats = {}
    for file in registrations:
        row = s.read_json(file)
        revision = row.get('revision') or file.parent.name
        identity = task_id or row.get('task_id') or row.get('task') or file.parent.parent.name
        reg_rel = file.relative_to(root).as_posix()
        pdf_rel = _relative(row.get('pdf_rel')) or file.with_name('resume.pdf').relative_to(root).as_posix()
        pdf_rel = pdf_rel if _optional_stamp(root, pdf_rel) is not None else None
        conn.execute(_DELIVERY_UPSERT, (identity, revision, reg_rel, pdf_rel, row.get('state')))
        count, latest = stats.get(identity, (0, None))
        if pdf_rel:
            candidate = (_file_stamp(file)[0], revision, pdf_rel)
            latest = max(latest, candidate) if latest else candidate
        stats[identity] = count + 1, latest
    return stats


def _sync_tasks(conn, root, delivery_stats):
    existing = {row['id']: row for row in conn.execute('SELECT * FROM tasks')}
    sizes = _memo(conn, _TASK_SIZE)
    seen = set()
    for file in _files(root, '任务/*/任务.json'):
        mtime, size = _file_stamp(file)
        prior = existing.get(file.parent.name)
        unchanged = prior is not None and (prior['mtime_ns'], sizes.get(prior['id'])) == (mtime, str(size))
        row = dict(prior) if unchanged else s.read_json(file)
        identity = row['id']
        seen.add(identity)
        count, latest = delivery_stats.get(identity, (0, None))
        pdf_rel = latest[2] if latest else None
        if not unchanged or (count, pdf_rel) != (prior['delivered_count'], prior['latest_pdf_rel']):
            _store_task(conn, row, count, pdf_rel, mtime)
        if sizes.get(identity) != str(size):
            conn.execute(_SET_META, (_TASK_SIZE + identity, str(size)))
    removed = existing.keys() - seen
    conn.executemany('DELETE FROM tasks WHERE id=?', ((key,) for key in removed))
    conn.executemany('DELETE FROM meta WHERE key=?', ((_TASK_SIZE + key,) for key in removed))


_GATE_UPSERT = """
INSERT OR REPLACE INTO screening_gates (
    case_id, job_id, stage, event_id, basis, gate, coverage, logic_result, is_selected
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _gate_values(case_id, row):
    return (
        case_id, row['job_id'], row['stage'], row.get('event_id') or row['id'],
        row.get('basis'), row.get('gate'), row.get('coverage'), row.get('logic_result'),
        int(bool(row.get('is_selected'))),
    )


def upsert_screening_case(root, case_id, gates_rows):
    with _writer(Path(root).absolute()) as conn:
        conn.execute('DELETE FROM screening_gates WHERE case_id=?', (case_id,))
        conn.executemany(_GATE_UPSERT, (_gate_values(case_id, row) for row in gates_rows))


def _sync_gates(conn, root):
    from . import screening

    conn.execute('DELETE FROM screening_gates')
    for file in _files(root, '筛选/*/记录.json'):
        case = screening.load(root, file.parent.name)
        case_id = case.get('id') or file.parent.name
        selected = {job_id for selection in case.get('selections', []) for job_id in selection.get('jobs', [])}
        latest = {(event['job_id'], event['stage']): event for event in case.get('events', [])}
        conn.executemany(_GATE_UPSERT, (
            _gate_values(case_id, {**event, 'is_selected': event['job_id'] in selected})
            for event in latest.values()
        ))


_SOURCE_UPSERT = """
INSERT OR REPLACE INTO legacy_sources (
    identity, legacy_id, role, mode, rel_path, original, relation_rel, state
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""


def _source_values(row):
    identity = row['identity']
    relative = _relative(row.get('rel_path', row.get('path')))
    mode = row.get('mode')
    if relative and relative.startswith(f'来源/{identity}/') and mode != 'in-place':
        # A copied directory shares its intake identity across archived files.
        identity = f'{identity}::{relative}'
    return (identity, row.get('legacy_id'), row.get('role'), mode, relative, row.get('original'),
            _relative(row.get('relation_rel') or row.get('relation')), row.get('state'))


@contextmanager
def defer_source_index(root):
    """Read saved source relations directly during intake and defer index writes to the caller."""
    token = _DEFERRED_SOURCE_INDEX.set(Path(root).absolute())
    try:
        yield
    finally:
        _DEFERRED_SOURCE_INDEX.reset(token)


def upsert_legacy_sources_batch(root, source_rows):
    root = Path(root).absolute()
    if _DEFERRED_SOURCE_INDEX.get() == root:
        return
    with _writer(root) as conn:
        conn.executemany(_SOURCE_UPSERT, (_source_values(row) for row in source_rows))


def _source_relation_rows(root):
    catalog = s.path(root, '来源/来源关系.json')
    if s.is_file(catalog):
        yield from s.read_json(catalog)
    for file in _files(root, '来源/关系/*/*.json'):
        row = s.read_json(file)
        if not (row.get('relation_rel') or row.get('relation')):
            row['relation_rel'] = file.relative_to(root).as_posix()
        yield row


def _sync_sources(conn, root):
    conn.execute('DELETE FROM legacy_sources')
    conn.executemany(_SOURCE_UPSERT, (_source_values(row) for row in _source_relation_rows(root)))


_RECORD_UPSERT = """
INSERT OR REPLACE INTO legacy_records (
    id, kind, actor, recorded_at, job_id, task_id, state, company, job_title, platform, mtime_ns, file_size
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _sync_records(conn, root):
    from .records import interpret_application

    known = {row['id']: (row['mtime_ns'], row['file_size']) for row in conn.execute(
        'SELECT id, mtime_ns, file_size FROM legacy_records')}
    seen = set()
    for file in _files(root, '业务记录/*/当前.json'):
        mtime, size = _file_stamp(file)
        if known.get(file.parent.name) == (mtime, size):
            seen.add(file.parent.name)
            continue
        row = s.read_json(file)
        data = row.get('data') or {}
        links = interpret_application(row)['links'] if row['kind'] == 'application' else data
        seen.add(row['id'])
        conn.execute(_RECORD_UPSERT, (
            row['id'], row['kind'], row.get('actor'), row.get('recorded_at'),
            links.get('job_id', row.get('job_id')), links.get('task_id', row.get('task_id')),
            data.get('state') or data.get('status') or row.get('state'),
            data.get('company', row.get('company')),
            data.get('job_title') or data.get('position') or row.get('job_title'),
            data.get('platform', row.get('platform')), mtime, size,
        ))
    conn.executemany('DELETE FROM legacy_records WHERE id=?', ((key,) for key in known.keys() - seen))


def _scan_files(conn, root):
    _sync_jobs(conn, root)
    conn.execute('DELETE FROM deliveries')
    _sync_tasks(conn, root, _store_deliveries(conn, root, _files(root, '交付/*/*/登记.json')))
    _sync_gates(conn, root)
    _sync_sources(conn, root)
    _sync_records(conn, root)


def _pending_state(directory):
    try:
        stamp = s.stat_path(directory).st_mtime_ns
        with s.scandir(directory) as entries:
            return stamp, next(entries, None) is not None
    except FileNotFoundError:
        return None, False


def _sync_files(conn, root):
    # File saves publish their pending transaction before changing any sources.
    # Detect overlapping saves without taking the caller's workspace lock.
    pending = s.path(root, '.pending')
    deadline = perf_counter() + 5
    while True:
        before = _pending_state(pending)
        if not before[1]:
            conn.execute('SAVEPOINT file_scan')
            try:
                _scan_files(conn, root)
            except FileNotFoundError:
                if _pending_state(pending) == before:
                    raise
            else:
                if _pending_state(pending) == before:
                    conn.execute('RELEASE file_scan')
                    return
            conn.execute('ROLLBACK TO file_scan')
            conn.execute('RELEASE file_scan')
        remaining = deadline - perf_counter()
        if remaining <= 0:
            raise s.WorkspaceBusyError(f'workspace files are changing or have a pending save: {pending}')
        sleep(min(0.02, remaining))


def rebuild(root, *, full=False) -> dict:
    start = perf_counter()
    root = Path(root).absolute()
    marker = s.path(root, STALE_MARKER_REL)
    for attempt in range(2):
        try:
            with _writer(root, full=full, rebuild_from_files=True) as conn:
                marker_stamp = _file_stamp(marker)
                _sync_files(conn, root)
                built_at = _timestamp()
                _write_meta(conn, root, built_at)
                counts = _counts(conn)
            break
        except sqlite3.DatabaseError as exc:
            if attempt or not _is_corrupt(exc):
                raise
            _remove_corrupt_db(root)
            full = True
    # Preserve a new invalidation published while the index was rebuilding.
    if marker_stamp is not None and _file_stamp(marker) == marker_stamp:
        s.unlink(marker, missing_ok=True)
    return {'db_path': str(db_path(root)), 'schema_version': SCHEMA_VERSION,
            'mode': 'full' if full else 'incremental', 'built_at': built_at,
            'counts': counts, 'elapsed_ms': (perf_counter() - start) * 1000}


def _query_existing(root, path, sql, params, *, casefold=False, immutable=None):
    if not s.is_file(path):
        return None
    with _connection(path, immutable=immutable) as conn:
        conn.execute('BEGIN')
        if not _has_current_schema(conn, root):
            return None
        if casefold:
            conn.create_function('casefold', 1, lambda value: (value or '').casefold(), deterministic=True)
        return [dict(row) for row in conn.execute(sql, params)]


def _read_rows(root, sql, params=(), *, casefold=False, allow_rebuild=True):
    root = Path(root).absolute()
    try:
        path = db_path(root)
        if s.exists(s.path(root, STALE_MARKER_REL)):
            rows = None
        elif not allow_rebuild and _has_active_wal(path):
            return None
        else:
            rows = _query_existing(root, path, sql, params, casefold=casefold,
                                   immutable=None if allow_rebuild else True)
    except (sqlite3.Error, OSError, ValueError) as exc:
        if not allow_rebuild:
            return None
        if not isinstance(exc, sqlite3.DatabaseError) or (not _is_corrupt(exc) and s.is_file(path)):
            raise
        rows = None
    if rows is not None or not allow_rebuild:
        return rows
    rebuild(root, full=True)
    rows = _query_existing(root, path, sql, params, casefold=casefold)
    if rows is None:
        raise sqlite3.DatabaseError(f'index schema unavailable after rebuild: {path}')
    return rows


def get_job_path(root, job_id) -> dict | None:
    """Look up a job in the existing index without rebuilding it."""
    rows = _read_rows(root, 'SELECT id, rel_dir, json_rel, jd_rel FROM jobs WHERE id=?',
                      (job_id,), allow_rebuild=False)
    return rows[0] if rows else None


def job_fingerprints(root) -> dict[str, tuple[int, int]] | None:
    rows = _read_rows(root, 'SELECT json_rel, mtime_ns, file_size FROM jobs', allow_rebuild=False)
    if rows is None:
        return None
    return {row['json_rel']: (row['mtime_ns'], row['file_size']) for row in rows}


def job_status_counts(root):
    rows = _read_rows(root, 'SELECT jd_status, count(*) AS n FROM jobs GROUP BY jd_status',
                      allow_rebuild=False)
    if rows is None:
        return None
    counts = {'全文': 0, '部分': 0, '摘要': 0, 'UNKNOWN': 0}
    for row in rows:
        status = row['jd_status']
        counts[status if status in counts else 'UNKNOWN'] += row['n']
    return counts


def job_fast_snapshot(root):
    """Fetch job fingerprints and JD status counts in one read-only SQLite query."""
    rows = _read_rows(root, 'SELECT json_rel, mtime_ns, file_size, jd_status FROM jobs',
                      allow_rebuild=False)
    if rows is None:
        return None
    fingerprints = {}
    counts = {'全文': 0, '部分': 0, '摘要': 0, 'UNKNOWN': 0}
    for row in rows:
        fingerprints[row['json_rel']] = (row['mtime_ns'], row['file_size'])
        status = row['jd_status']
        counts[status if status in counts else 'UNKNOWN'] += 1
    return fingerprints, counts


def job_link_candidates(root):
    return _read_rows(root, 'SELECT id, company, title FROM jobs', allow_rebuild=False)


def _search_terms(query):
    terms = [term for term in re.findall(r'[^"\s\x00]+', query) if any(char.isalnum() for char in term)]
    return terms or [query.strip()]


def query_jobs(root, *, company=None, batch=None, jd_status=None, availability=None, q=None,
               limit=None, offset=0, allow_rebuild=True) -> list[dict] | None:
    """Query the index, or return None when a strict read needs a file fallback."""
    sql = 'SELECT j.* FROM jobs AS j'
    clauses, params = [], []
    needs_casefold = bool(company or batch)
    if q and q.strip():
        terms = _search_terms(q)
        indexed = [term for term in terms if len(term) >= 3 and '\x00' not in term]
        short = [term for term in terms if term not in indexed]
        sql += ' JOIN jobs_fts ON jobs_fts.rowid=j.rowid'
        if indexed:
            clauses.append('jobs_fts MATCH ?')
            params.append(' AND '.join('"' + term.replace('"', '""') + '"' for term in indexed))
        # Trigram cannot match one or two characters, including short CJK queries.
        for term in short:
            fields = ('company', 'title', 'locations', 'jd_text')
            clauses.append('(' + ' OR '.join(f'instr(casefold(jobs_fts.{f}), ?) > 0' for f in fields) + ')')
            params.extend([term.casefold()] * len(fields))
            needs_casefold = True
    if company:
        clauses.append('instr(casefold(j.company), ?) > 0')
        params.append(company.casefold())
    if batch:
        clauses.append('(instr(casefold(j.batch), ?) > 0 OR instr(casefold(j.id), ?) > 0)')
        params.extend((batch.casefold(), batch.casefold()))
    for column, value in (('jd_status', jd_status), ('availability', availability)):
        if value is not None:
            clauses.append(f'j.{column}=?')
            params.append(value)
    if clauses:
        sql += ' WHERE ' + ' AND '.join(clauses)
    sql += ' ORDER BY j.id LIMIT ? OFFSET ?'
    params.extend((-1 if limit is None else limit, offset))
    rows = _read_rows(root, sql, params, casefold=needs_casefold, allow_rebuild=allow_rebuild)
    if rows is None:
        return None
    for row in rows:
        row['missing_fields'] = json.loads(row.pop('missing_fields_json') or '[]')
        if row['locations'] is not None:
            row['locations'] = json.loads(row['locations'])
        row['jd'] = row['jd_rel']
    return rows


def search_jobs_fts(root, query, *, limit=100) -> list[dict]:
    if not query.strip():
        return []
    return query_jobs(root, q=query, limit=limit)


def _filtered_rows(root, table, order, filters):
    clauses, params = [], []
    for column, value in filters.items():
        if value is not None:
            clauses.append(f'{column}=?')
            params.append(value)
    where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
    return _read_rows(root, f'SELECT * FROM {table}{where} ORDER BY {order}', params)


def query_legacy_sources(root, *, legacy_id=None, rel_path=None, mode=None) -> list[dict]:
    deferred_root = _DEFERRED_SOURCE_INDEX.get()
    relative = _relative(rel_path)
    if deferred_root is not None and deferred_root == Path(root).absolute():
        return [
            row for row in _source_relation_rows(deferred_root)
            if (legacy_id is None or row.get('legacy_id') == legacy_id)
            and (relative is None or _relative(row.get('rel_path', row.get('path'))) == relative)
            and (mode is None or row.get('mode') == mode)
        ]
    return _filtered_rows(root, 'legacy_sources', 'identity', {
        'legacy_id': legacy_id, 'rel_path': relative, 'mode': mode,
    })


def query_legacy_records(root, *, kind=None, job_id=None, task_id=None) -> list[dict]:
    return _filtered_rows(root, 'legacy_records', 'id', {'kind': kind, 'job_id': job_id, 'task_id': task_id})
