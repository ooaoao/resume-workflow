import difflib
import hashlib
import re
from pathlib import Path
from . import storage as s

_CN_NUM = {'一': '1', '二': '2', '三': '3', '四': '4', '五': '5', '六': '6', '七': '7', '八': '8', '九': '9', '十': '10'}
_H2_RE = re.compile(r'^##\s+(?:([一二三四五六七八九十]+)、\s*)?(.+?)(?:\s*\{#([A-Za-z0-9._-]+)\})?\s*$')
_H3_RE = re.compile(r'^###\s+(?:(\d+(?:\.\d+)+)\s+)?(.+?)(?:\s*\{#([A-Za-z0-9._-]+)\})?\s*$')


def _entry_digest(lines):
    normalized = '\n'.join(lines).strip('\n')
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()


def parse_entries(text):
    """Zero-intrusion parser mapping ## chapters and ### numbered items to stable entry IDs and hashes."""
    raw = str(text or '').replace('\r\n', '\n')
    lines = raw.splitlines()
    if not lines:
        return []

    chapters = []
    current_chapter = None
    current_sub = None
    for idx, line in enumerate(lines, 1):
        m2 = _H2_RE.match(line)
        if m2:
            if current_sub is not None and current_chapter is not None:
                current_sub['end_line'] = idx - 1
                current_chapter['subs'].append(current_sub)
                current_sub = None
            if current_chapter is not None:
                current_chapter['end_line'] = idx - 1
                chapters.append(current_chapter)
            cn_key = m2.group(1)
            clean_title = m2.group(2).strip()
            anchor = m2.group(3)
            chap_label = f'{cn_key}、{clean_title}' if cn_key else clean_title
            current_chapter = {
                'index': len(chapters) + 1,
                'chapter_key': cn_key,
                'title': clean_title,
                'chapter': chap_label,
                'anchor': anchor,
                'heading': line.strip(),
                'start_line': idx,
                'end_line': idx,
                'lines': [line],
                'subs': [],
            }
            continue
        if current_chapter is None:
            continue
        m3 = _H3_RE.match(line)
        if m3:
            if current_sub is not None:
                current_sub['end_line'] = idx - 1
                current_chapter['subs'].append(current_sub)
            current_sub = {
                'num': m3.group(1),
                'title': m3.group(2).strip(),
                'anchor': m3.group(3),
                'heading': line.strip(),
                'start_line': idx,
                'end_line': idx,
                'lines': [line],
            }
            current_chapter['lines'].append(line)
            continue
        current_chapter['lines'].append(line)
        if current_sub is not None:
            current_sub['lines'].append(line)

    if current_sub is not None and current_chapter is not None:
        current_sub['end_line'] = len(lines)
        current_chapter['subs'].append(current_sub)
    if current_chapter is not None:
        current_chapter['end_line'] = len(lines)
        chapters.append(current_chapter)

    entries = []
    used_ids = set()

    def alloc_id(candidate):
        eid = candidate
        suffix = 2
        while eid in used_ids:
            eid = f'{candidate}-{suffix}'
            suffix += 1
        used_ids.add(eid)
        return eid

    for ch in chapters:
        if ch['subs']:
            for sub_idx, sub in enumerate(ch['subs'], 1):
                base_id = sub['anchor'] or sub['num'] or f"ch{ch['index']}-{sub_idx}"
                eid = alloc_id(base_id)
                entries.append({
                    'id': eid,
                    'chapter': ch['chapter'],
                    'chapter_key': ch['chapter_key'],
                    'title': sub['title'],
                    'heading': sub['heading'],
                    'level': 3,
                    'start_line': sub['start_line'],
                    'end_line': sub['end_line'],
                    'sha256': _entry_digest(sub['lines']),
                    'text': '\n'.join(sub['lines']).strip('\n'),
                })
        else:
            base_id = ch['anchor'] or (_CN_NUM.get(ch['chapter_key']) if ch['chapter_key'] else None) or f"ch{ch['index']}"
            eid = alloc_id(base_id)
            entries.append({
                'id': eid,
                'chapter': ch['chapter'],
                'chapter_key': ch['chapter_key'],
                'title': ch['title'],
                'heading': ch['heading'],
                'level': 2,
                'start_line': ch['start_line'],
                'end_line': ch['end_line'],
                'sha256': _entry_digest(ch['lines']),
                'text': '\n'.join(ch['lines']).strip('\n'),
            })
    return entries


def diff_entries(old_text, new_text):
    old_entries = parse_entries(old_text)
    new_entries = parse_entries(new_text)
    old_map = {e['id']: e for e in old_entries}
    new_map = {e['id']: e for e in new_entries}
    added = []
    removed = []
    modified = []
    unchanged_count = 0
    for e in new_entries:
        eid = e['id']
        if eid not in old_map:
            added.append({'id': eid, 'chapter': e['chapter'], 'title': e['title']})
        elif old_map[eid]['sha256'] != e['sha256']:
            modified.append({
                'id': eid,
                'chapter': e['chapter'],
                'title': e['title'],
                'old_sha256': old_map[eid]['sha256'],
                'new_sha256': e['sha256'],
            })
        else:
            unchanged_count += 1
    for e in old_entries:
        if e['id'] not in new_map:
            removed.append({'id': e['id'], 'chapter': e['chapter'], 'title': e['title']})
    return {
        'added': added,
        'removed': removed,
        'modified': modified,
        'unchanged_count': unchanged_count,
    }

def is_job_note(name) -> bool:
    parts = str(name).split('/')
    return len(parts) == 3 and parts[0] == '岗位' and parts[2] == '备注'


_PRIMARY_NAMES = ('背景', '兴趣', '偏好')


def rel(name, root=None):
    if name in _PRIMARY_NAMES:
        return f'主资料/{name}.md'
    parts = name.split('/')
    if len(parts) == 3 and parts[0] == '岗位' and parts[2] == '备注':
        from . import jobs
        jid = jobs.business_id(parts[1])
        if root is not None:
            return f'{jobs.job_dir_rel(root, jid)}/备注.md'
        return name + '.md'
    raise ValueError('material name must be 背景/兴趣/偏好 or 岗位/<id>/备注')

def version(root, name, revision):
    return s.path(root, f'历史/主资料/{name}/{revision}/内容.md').read_text(encoding='utf8')

def initialize(root, name, text):
    with s.lock(root):
        rel_path = rel(name, root=root)
        p = s.path(root, rel_path)
        if p.exists():
            raise FileExistsError(p)
        _validate(text, p)
        s.commit(root, {rel_path: text.encode('utf8')})
    return read_material(root, name)

def _validate(text, p):
    if not isinstance(text, str) or not text.strip() or '\x00' in text:
        raise ValueError(str(p) + ': Markdown text is empty or contains NUL')


def validate_text(text, path='<material>'):
    _validate(text, path)


def _index(name, revision, text, *, root=None):
    paragraphs = []
    heading = ''
    block = []
    start = 1
    for number, line in enumerate(text.splitlines() + [''], 1):
        if line.startswith('#'):
            heading = line.strip()
        if line.strip():
            if not block:
                start = number
            block.append(line)
        elif block:
            paragraphs.append({'heading': heading, 'line': start, 'text': '\n'.join(block)})
            block = []
    entries = [
        {k: e[k] for k in ('id', 'chapter', 'title', 'level', 'start_line', 'end_line', 'sha256')}
        for e in parse_entries(text)
    ]
    return {'name': name, 'revision': revision, 'path': rel(name, root=root), 'paragraphs': paragraphs, 'entries': entries}


def peek_material(root, name, *, missing_ok=False):
    rel_path = rel(name, root=root)
    p = s.path(root, rel_path)
    if not s.exists(p):
        if missing_ok or is_job_note(name):
            return {'name': name, 'path': rel_path, 'exists': False, 'text': '', 'revision': None, 'dirty': False}
        raise FileNotFoundError(str(p))
    raw = s.read_bytes(p)
    try:
        text = raw.decode('utf-8-sig').replace('\r\n', '\n')
        _validate(text, p)
    except (UnicodeError, ValueError) as exc:
        raise ValueError(f'{p}: Markdown/UTF-8: {exc}') from exc
    head = s.path(root, f'历史/主资料/{name}/current.json')
    old = s.read_json(head) if s.exists(head) else None
    if old and version(root, name, old['revision']) == text:
        revision = old['revision']
        dirty = False
    else:
        revision = old['revision'] if old else None
        dirty = True
    return {'name': name, 'path': rel_path, 'exists': True, 'text': text, 'revision': revision, 'dirty': dirty}


def read_readonly(root, name):
    mat = peek_material(root, name)
    return mat['text'], mat['revision']


_read_readonly = read_readonly


def list_entries(root, name='背景'):
    text, revision = read_readonly(root, name)
    entries = [
        {k: e[k] for k in ('id', 'chapter', 'title', 'level', 'start_line', 'end_line', 'sha256')}
        for e in parse_entries(text)
    ]
    return {
        'name': name,
        'path': rel(name, root=root),
        'revision': revision,
        'count': len(entries),
        'entries': entries,
    }


def _number_award_tables(section_lines):
    out = []
    i = 0
    n = len(section_lines)
    sep_re = re.compile(r'^\s*:?-{2,}:?\s*$')
    while i < n:
        line = section_lines[i]
        if re.match(r'^\s*\|.*\|\s*$', line) and i + 1 < n and re.match(r'^\s*\|.*\|\s*$', section_lines[i + 1]):
            header_cells = [c.strip() for c in re.split(r'(?<!\\)\|', line.strip()[1:-1])]
            sep_cells = [c.strip() for c in re.split(r'(?<!\\)\|', section_lines[i + 1].strip()[1:-1])]
            if header_cells and all(sep_re.match(c) for c in sep_cells) and header_cells[0] != '序号':
                out.append('| 序号 | ' + ' | '.join(header_cells) + ' |')
                out.append('| --- | ' + ' | '.join(sep_cells) + ' |')
                i += 2
                row_idx = 1
                while i < n and re.match(r'^\s*\|.*\|\s*$', section_lines[i]):
                    row_cells = [c.strip() for c in re.split(r'(?<!\\)\|', section_lines[i].strip()[1:-1])]
                    out.append(f'| {row_idx} | ' + ' | '.join(row_cells) + ' |')
                    row_idx += 1
                    i += 1
                continue
        out.append(line)
        i += 1
    return out


def _should_number_section_tables(chapter_key, title, checklist_cfg):
    chapters = checklist_cfg.get('number_table_chapters') or ()
    keywords = checklist_cfg.get('number_table_title_keywords') or ()
    if chapter_key and (chapter_key in chapters or _CN_NUM.get(chapter_key) in chapters):
        return True
    if title and any(kw and kw in title for kw in keywords):
        return True
    return False


def export_application_checklist(root, *, name='背景', output=None):
    """Derive a structured online-application checklist Markdown strictly from primary material (read-only on primary files)."""
    from . import profile_config
    checklist_cfg = profile_config.load_profile(root)['checklist']
    source = peek_material(root, name)
    text = source['text']
    rel_path = source['path']
    dirty = source['dirty']
    revision = None if dirty else source['revision']
    base_revision = source['revision'] if dirty else None
    entries = parse_entries(text)
    lines = text.splitlines()
    sections = []
    first_h2 = next((idx for idx, line in enumerate(lines) if _H2_RE.match(line)), None)
    if first_h2 is None:
        body_lines = lines
    else:
        body_lines = []
        current_key = None
        current_title = ''
        chunk = []
        for line in lines[first_h2:]:
            m2 = _H2_RE.match(line)
            if m2:
                if chunk:
                    should_num = _should_number_section_tables(current_key, current_title, checklist_cfg)
                    body_lines.extend(_number_award_tables(chunk) if should_num else chunk)
                current_key = m2.group(1)
                current_title = m2.group(2).strip()
                sections.append(f'{current_key}、{current_title}' if current_key else current_title)
                chunk = [line]
            else:
                chunk.append(line)
        if chunk:
            should_num = _should_number_section_tables(current_key, current_title, checklist_cfg)
            body_lines.extend(_number_award_tables(chunk) if should_num else chunk)

    rev_label = revision or 'uncommitted'
    if base_revision:
        rev_label += f'，基于 {base_revision}'
    header = (
        f'# 网申直填清单（自动派生）\n\n'
        f'<!-- DERIVED-ARTIFACT: 由 resume_workflow material checklist 自动派生，严禁作为第二套事实源手工修改 -->\n'
        f'> 派生来源：`{rel_path}`（版本 `{rev_label}`）｜条目数：`{len(entries)}`｜请始终只维护正式背景文件，需要更新清单时重新执行派生命令。\n\n'
    )
    markdown = header + '\n'.join(body_lines).strip() + '\n'
    result = {
        'source': rel_path,
        'revision': revision,
        'dirty': dirty,
        'base_revision': base_revision,
        'entry_count': len(entries),
        'sections': sections,
    }
    if output is not None:
        out_path = Path(output).resolve()
        materials_dir = s.path(root, '主资料').resolve()
        if out_path == materials_dir or materials_dir in out_path.parents:
            raise ValueError('checklist output must not overwrite primary materials')
        s.atomic(out_path, markdown.encode('utf-8'))
        result['output'] = str(out_path)
    else:
        result['markdown'] = markdown
    return result


def _accepted(name, text, revision=None, *, root=None):
    revision = revision or s.uid()
    row = {'name': name, 'revision': revision, 'path': rel(name, root=root)}
    changes = {
        f'历史/主资料/{name}/{revision}/内容.md': text.encode('utf8'),
        f'历史/主资料/{name}/current.json': s.json_bytes(row),
    }
    return row, changes

def accept_material(root, name):
    rel_path = rel(name, root=root)
    p = s.path(root, rel_path)
    raw = p.read_bytes()
    try:
        text = raw.decode('utf-8-sig').replace('\r\n', '\n')
        _validate(text, p)
    except (UnicodeError, ValueError) as exc:
        invalid = f'历史/主资料/{name}/invalid-{s.uid()}/原件.bin'
        s.commit(root, {invalid: raw})
        raise ValueError(f'{p}: Markdown/UTF-8: {exc}') from exc
    head_rel = f'历史/主资料/{name}/current.json'
    head = s.path(root, head_rel)
    old = s.read_json(head) if head.exists() else None
    if old and version(root, name, old['revision']) == text:
        return {**old, 'path': rel_path, 'text': text}
    result, changes = _accepted(name, text, root=root)
    s.commit(root, changes)
    return {**result, 'text': text}

_read = accept_material


def read_material(root, name):
    with s.lock(root):
        return accept_material(root, name)

def merge(base, current, proposed):
    if current == base:
        return proposed
    if proposed == base or current == proposed:
        return current
    a = base.splitlines(keepends=True)

    def edits(value):
        b = value.splitlines(keepends=True)
        return [(i, j, b[x:y]) for tag, i, j, x, y in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if tag != 'equal']
    left, right = (edits(current), edits(proposed))
    for i, j, value in left:
        for x, y, other in right:
            if (i, j, value) == (x, y, other):
                continue
            if max(i, x) < min(j, y) or (i == j and x <= i <= y) or (x == y and i <= x <= j):
                return None
    changes = left + [e for e in right if e not in left]
    for i, j, value in sorted(changes, reverse=True):
        a[i:j] = value
    return ''.join(a)

def write_material(root, name, base_revision, proposed_text):
    with s.lock(root):
        return write_material_locked(root, name, base_revision, proposed_text)


def write_material_locked(root, name, base_revision, proposed_text, on_saved=None):
    """Caller holds lock; supplements add their result to this same save."""
    rel_path = rel(name, root=root)
    target = s.path(root, rel_path)
    _validate(proposed_text, target)
    if is_job_note(name) and not s.exists(target):
        if base_revision not in (None, ''):
            head = s.path(root, f'历史/主资料/{name}/current.json')
            old = s.read_json(head) if s.exists(head) else None
            if not old or old.get('revision') != base_revision:
                return _conflict(root, name, '', proposed_text, old.get('revision') if old else None)
        row, accepted = _accepted(name, proposed_text, root=root)
        result = {'status': 'saved', **row, 'text': proposed_text}
        changes = {rel_path: proposed_text.encode('utf8'), **accepted}
        if on_saved is not None:
            changes.update(on_saved(result))
        try:
            s.commit(root, changes, {rel_path: None})
        except s.Conflict:
            return _conflict(root, name, '', proposed_text, None)
        return result
    base = version(root, name, base_revision)
    current = accept_material(root, name)
    merged = merge(base, current['text'], proposed_text)
    if merged is None:
        return _conflict(root, name, base, proposed_text, current['revision'])
    before = target.read_bytes()
    if before.decode('utf-8-sig').replace('\r\n', '\n') != current['text']:
        return _conflict(root, name, base, proposed_text, current['revision'])
    row, accepted = _accepted(name, merged, current['revision'] if merged == current['text'] else None, root=root)
    result = {'status': 'saved', **row, 'text': merged}
    changes = {rel_path: merged.encode('utf8'), **accepted}
    if on_saved is not None:
        changes.update(on_saved(result))
    try:
        s.commit(root, changes, {rel_path: before})
    except s.Conflict:
        return _conflict(root, name, base, proposed_text, current['revision'])
    return result


_write = write_material_locked


def _existing_primary_names(root):
    return [name for name in _PRIMARY_NAMES if s.is_file(s.path(root, rel(name)))]


def search(root, query, names=None):
    """Literal retrieval, no relevance scores or job-fit judgments."""
    names = names if names is not None else _existing_primary_names(root)
    terms = query.casefold().split()
    if not terms:
        raise ValueError('nonempty retrieval query required')
    result = []
    for name in names:
        current = peek_material(root, name)
        effective_rev = None if current['dirty'] else current['revision']
        index = _index(name, effective_rev, current['text'], root=root)
        for paragraph in index['paragraphs']:
            if all(term in paragraph['text'].casefold() for term in terms):
                row = {'name': name, 'path': rel(name, root=root), 'revision': effective_rev, **paragraph}
                if current['dirty']:
                    row['dirty'] = True
                    row['base_revision'] = current['revision']
                result.append(row)
    return result


def reindex(root, names=None):
    with s.lock(root):
        names = names if names is not None else _existing_primary_names(root)
        return [accept_material(root, name)['revision'] for name in names]

def _conflict(root, name, base, proposed_text, revision):
    folder = f'历史/主资料/{name}/conflict-{s.uid()}'
    rel_path = rel(name, root=root)
    current = s.path(root, rel_path).read_bytes() if s.exists(s.path(root, rel_path)) else b''
    for filename, data in [('base.md', base.encode('utf8')), ('current.md', current), ('proposed.md', proposed_text.encode('utf8'))]:
        s.atomic(s.path(root, f'{folder}/{filename}'), data)
    return {'status': 'conflict', 'conflict': folder, 'current_revision': revision}
