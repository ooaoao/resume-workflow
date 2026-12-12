"""Online-application copy registry: staleness radar, exact char-count audit, and snippet lookup."""
from datetime import datetime, timezone
from hashlib import sha256
import os
import re
from pathlib import Path

from . import materials, profile_config, storage as s

DEFAULT_WEBCOPY_REL = '网申资料/背景素材库_网申直填专用版.md'
SYNC_STATE_REL = '网申资料/.webcopy-sync.json'

DEFAULT_ENTRY_MAPPINGS = {}
SUMMARY_WEBCOPY_IDS = ()
_CORE_EXPERIENCE_PREFIXES = ()

_SNIPPET_LABEL_RE = re.compile(r'^- \*\*([^*]+)\*\*\s*(.*)$')
_H4_RE = re.compile(r'^####\s+(.+?)\s*$')
_GLUED_HEADING_RE = re.compile(r'\|\s*(#{2,4}\s+.+?)\s*$')
_INCLUDE_LABEL_RE = re.compile(r'(?:详版|短版|直填|综合概述|项目简介|个人职责|字以内|参考回答)')
_EXCLUDE_LABEL_RE = re.compile(r'(?:补充|备查|填报提示|家庭成员|紧急联系人|学校名称)')
_LIMIT_RE = re.compile(r'(?:(\d+)\s*字以内|适合\s*\d+[—–-]\s*(\d+)\s*字)')
_EXACT_CLAIM_RE = re.compile(r'(\d+)\s*字符')
_APPROX_CLAIM_RE = re.compile(r'约\s*(\d+)\s*字')
_TODO_RE = re.compile(r'【待补充[^】]*】')
_TABLE_ROW_RE = re.compile(r'^\s*\|.*\|\s*$')
_TABLE_SEPARATOR_RE = re.compile(r'^\s*:?-{2,}:?\s*$')


def _is_snippet_label(label, current_h4):
    if _EXCLUDE_LABEL_RE.search(label):
        return False
    if _INCLUDE_LABEL_RE.search(label):
        return True
    if current_h4 and '问题' in current_h4:
        return True
    return False


def _extract_claimed_counts(label):
    claimed_limit = None
    m_lim = _LIMIT_RE.search(label)
    if m_lim:
        claimed_limit = int(m_lim.group(1) or m_lim.group(2))
    claimed_exact = None
    m_ex = _EXACT_CLAIM_RE.search(label)
    if m_ex:
        claimed_exact = int(m_ex.group(1))
    claimed_approx = None
    m_ap = _APPROX_CLAIM_RE.search(label)
    if m_ap:
        claimed_approx = int(m_ap.group(1))
    return claimed_limit, claimed_approx, claimed_exact


def _table_cells(line):
    return [cell.strip() for cell in re.split(r'(?<!\\)\|', line.strip()[1:-1])]


def _starts_table(lines, i):
    if i + 1 >= len(lines) or not all(_TABLE_ROW_RE.match(line) for line in lines[i:i + 2]):
        return False
    separators = _table_cells(lines[i + 1])
    return len(_table_cells(lines[i])) == len(separators) and all(
        _TABLE_SEPARATOR_RE.match(cell) for cell in separators
    )


def _parse_fields(entry_text):
    fields = []
    lines = entry_text.splitlines()
    i = 0
    while i < len(lines) - 1:
        if _starts_table(lines, i):
            i += 2
            while i < len(lines) and _TABLE_ROW_RE.match(lines[i]):
                cells = _table_cells(lines[i])
                if len(cells) >= 2 and cells[0]:
                    fields.append({'field': cells[0], 'value': cells[1], 'extra': cells[2:]})
                i += 1
            continue
        i += 1
    return fields


def _parse_entry_snippets(entry):
    snippets = []
    lines = entry['text'].splitlines()
    current_h4 = None
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        mh4 = _H4_RE.match(line)
        if mh4:
            current_h4 = mh4.group(1).strip()
            i += 1
            continue
        ms = _SNIPPET_LABEL_RE.match(line)
        if not ms or not _is_snippet_label(ms.group(1).strip(), current_h4):
            i += 1
            continue
        label = ms.group(1).strip()
        tail = ms.group(2).lstrip('：: ').strip()
        body_lines = [tail] if tail else []
        start_line = entry['start_line'] + i
        j = i + 1
        while j < n:
            nxt = lines[j]
            if _SNIPPET_LABEL_RE.match(nxt) or _H4_RE.match(nxt) or nxt.strip() == '---':
                break
            if nxt.startswith('#'):
                break
            if _starts_table(lines, j) or (_TABLE_ROW_RE.match(nxt) and not body_lines):
                break
            if nxt.strip():
                body_lines.append(nxt[2:] if nxt.startswith('  ') else nxt.strip())
            elif body_lines:
                body_lines.append('')
            j += 1
        body_text = '\n'.join(body_lines).strip()
        if body_text:
            char_count = len(body_text)
            char_no_nl = len(body_text.replace('\n', ''))
            claimed_limit, claimed_approx, claimed_exact = _extract_claimed_counts(label)
            ref_count = claimed_exact if claimed_exact is not None else claimed_approx
            drift = (char_count - ref_count) if ref_count is not None else None
            snippets.append({
                'entry_id': entry['id'],
                'entry_title': entry['title'],
                'question': current_h4,
                'label': label,
                'start_line': start_line,
                'text': body_text,
                'char_count': char_count,
                'char_count_no_newline': char_no_nl,
                'claimed_limit': claimed_limit,
                'claimed_approx': claimed_approx,
                'claimed_exact': claimed_exact,
                'exceeds_limit': bool(claimed_limit is not None and char_count > claimed_limit),
                'count_diff': drift,
                'fits': {
                    '200': char_count <= 200,
                    '300': char_count <= 300,
                    '500': char_count <= 500,
                },
            })
        i = j
    return snippets


def parse_webcopy(text):
    """Read-only parser extracting fields, copyable snippets, exact char counts, todos and layout flaws."""
    raw = str(text or '').replace('\r\n', '\n')
    format_issues = []
    for line_no, line in enumerate(raw.splitlines(), 1):
        mg = _GLUED_HEADING_RE.search(line)
        if mg:
            format_issues.append({
                'line': line_no,
                'code': 'heading_glued_to_table',
                'detail': f'标题 `{mg.group(1)}` 粘连在表格行尾，建议换行并空一行分隔',
                'snippet': line.strip(),
            })

    entries = materials.parse_entries(raw)
    all_snippets = []
    todos = []
    parsed_entries = []
    for entry in entries:
        fields = _parse_fields(entry['text'])
        snippets = _parse_entry_snippets(entry)
        all_snippets.extend(snippets)
        for offset, eline in enumerate(entry['text'].splitlines()):
            for tm in _TODO_RE.finditer(eline):
                todos.append({
                    'entry_id': entry['id'],
                    'entry_title': entry['title'],
                    'line': entry['start_line'] + offset,
                    'placeholder': tm.group(0),
                })
        parsed_entries.append({
            'id': entry['id'],
            'chapter': entry['chapter'],
            'title': entry['title'],
            'start_line': entry['start_line'],
            'end_line': entry['end_line'],
            'sha256': entry['sha256'],
            'fields': fields,
            'snippets': snippets,
        })

    return {
        'entries': parsed_entries,
        'entry_map': {e['id']: e for e in parsed_entries},
        'snippets': all_snippets,
        'todos': todos,
        'format_issues': format_issues,
    }


def _resolve_webcopy_path(root, webcopy_file=None, *, must_exist=False):
    root = Path(root).absolute()
    if webcopy_file is None:
        p = s.path(root, DEFAULT_WEBCOPY_REL)
    else:
        cand = Path(str(webcopy_file).replace('\\', '/'))
        if cand.is_absolute():
            s.path(cand.parent, cand.name)
            p = Path(os.path.abspath(cand))
        else:
            p = s.path(root, cand)
    if must_exist and not s.is_file(p):
        raise FileNotFoundError('webcopy file not found: ' + str(p))
    return p


def export_payload(root, *, webcopy_file=None, source_material='背景', output=None) -> dict:
    """Export a structured form-filling payload without accepting material edits."""
    root = Path(root).absolute()
    wc_path = _resolve_webcopy_path(root, webcopy_file, must_exist=True)
    source = materials.peek_material(root, source_material, missing_ok=True)
    parsed = parse_webcopy(s.read_bytes(wc_path).decode('utf-8-sig'))
    wc_rel = wc_path.relative_to(root).as_posix() if wc_path.is_relative_to(root) else str(wc_path)

    snippet_keys = ('label', 'question', 'char_count', 'claimed_limit', 'exceeds_limit', 'fits', 'text')
    entries = [
        {
            'id': entry['id'],
            'chapter': entry['chapter'],
            'title': entry['title'],
            'fields': entry['fields'],
            'snippets': [
                {key: snippet[key] for key in snippet_keys}
                for snippet in entry['snippets']
            ],
        }
        for entry in parsed['entries']
    ]
    payload = {
        'schema_version': 1,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'source_material': source_material,
        'source_revision': source['revision'],
        'webcopy_path': wc_rel,
        'entries': entries,
        'todos': parsed['todos'],
        'format_issues': parsed['format_issues'],
    }
    if source['dirty']:
        payload.update(_source_version(source))
    if output is not None:
        out_path = Path(output).resolve()
        if out_path.is_relative_to(s.path(root, '主资料').resolve()):
            raise ValueError('payload output must not overwrite primary materials')
        if (
            out_path == wc_path.resolve()
            or out_path.is_relative_to(s.path(root, '网申资料').resolve())
            or out_path.is_relative_to(s.path(root, '历史/主资料').resolve())
        ):
            raise ValueError('payload output must be outside Webcopy and material history')
        s.atomic(out_path, s.json_bytes(payload))
        payload['output'] = str(out_path)
    return payload


def _sync_state_path(root, wc_path, source_material):
    if wc_path == root / DEFAULT_WEBCOPY_REL and source_material == '背景':
        return SYNC_STATE_REL
    relative = wc_path.relative_to(root) if wc_path.is_relative_to(root) else wc_path
    identity = s.json_bytes([os.path.normcase(relative.as_posix()), source_material])
    return f'网申资料/.webcopy-sync/{sha256(identity).hexdigest()}.json'


def _read_sync_state(root, state_rel, wc_path, source_material):
    root = Path(os.path.abspath(root))
    expected_path = Path(os.path.abspath(wc_path))
    for relative in dict.fromkeys((state_rel, SYNC_STATE_REL)):
        path = s.path(root, relative)
        if not s.is_file(path):
            continue
        state = s.read_json(path)
        recorded = state.get('webcopy_path')
        if state.get('source_material') != source_material or not isinstance(recorded, str):
            continue
        recorded_path = Path(recorded.replace('\\', '/'))
        normalized = Path(os.path.abspath(root / recorded_path))
        if not recorded_path.is_absolute() and (recorded_path.anchor or not normalized.is_relative_to(root)):
            continue
        if normalized == expected_path:
            return relative, state
    return None, None


def _source_version(source):
    dirty = source['dirty']
    return {
        'source_revision': None if dirty else source['revision'],
        'source_dirty': dirty,
        'source_base_revision': source['revision'] if dirty else None,
    }


def _entry_mappings(profile_webcopy):
    return {**DEFAULT_ENTRY_MAPPINGS, **profile_webcopy['entry_mappings']}


def _mapped_targets(source_id, wc_map, mappings):
    if source_id in mappings:
        return [wid for wid in mappings[source_id] if wid in wc_map]
    reserved_by_others = {
        wid
        for k, targets in mappings.items()
        if k != source_id
        for wid in targets
    }
    if source_id in wc_map and source_id not in reserved_by_others:
        return [source_id]
    return []


def _check_source_coverage(source_entries, parsed_wc, mappings, merged_entry_rules=None):
    wc_map = parsed_wc['entry_map']
    mapped_wc_ids = set()
    mapped_pairs = []
    missing_in_webcopy = []
    merged_in_other = []
    rules = merged_entry_rules if isinstance(merged_entry_rules, list) else []

    for se in source_entries:
        sid = se['id']
        targets = _mapped_targets(sid, wc_map, mappings)
        if targets:
            mapped_wc_ids.update(targets)
            mapped_pairs.append({'source_id': sid, 'source_title': se['title'], 'webcopy_ids': targets})
            continue
        matched_rule = False
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            rule_sid = rule.get('source_id')
            keyword = rule.get('keyword')
            target_ids = rule.get('target_webcopy_ids') or []
            if not rule_sid or not keyword or not isinstance(target_ids, (list, tuple)):
                continue
            if sid == rule_sid and keyword in se.get('text', ''):
                holders = [
                    wid for wid in target_ids
                    if wid in wc_map and any(keyword in str(item) for item in (wc_map[wid]['fields'], wc_map[wid]['snippets']))
                ]
                if holders:
                    merged_in_other.append({
                        'source_id': sid,
                        'source_title': se['title'],
                        'covered_by_webcopy_ids': holders,
                        'note': rule.get('note') or '条目内容已并入其他网申条目',
                    })
                    matched_rule = True
                    break
        if matched_rule:
            continue
        missing_in_webcopy.append({'source_id': sid, 'chapter': se['chapter'], 'title': se['title']})

    webcopy_only = [
        {'id': wid, 'chapter': wc_map[wid]['chapter'], 'title': wc_map[wid]['title']}
        for wid in wc_map
        if wid not in mapped_wc_ids
    ]
    return {
        'source_count': len(source_entries),
        'webcopy_count': len(wc_map),
        'mapped_count': len(mapped_pairs) + len(merged_in_other),
        'missing_in_webcopy': missing_in_webcopy,
        'merged_in_other_entries': merged_in_other,
        'webcopy_only_entries': webcopy_only,
    }


def status_summary(root):
    wc_stat = status(root, allow_missing=True)
    if not wc_stat.get('exists'):
        return {}
    return {
        'path': wc_stat['webcopy_path'],
        'sync_initialized': wc_stat['sync']['initialized'],
        'stale_count': wc_stat['sync']['stale_count'],
        'missing_in_webcopy_count': len(wc_stat['coverage']['missing_in_webcopy']),
        'format_issues_count': wc_stat['quality']['format_issues_count'],
        'over_limit_count': wc_stat['quality']['over_limit_count'],
        'todo_count': wc_stat['quality']['todo_count'],
        'snippet_count': wc_stat['quality']['snippet_count'],
    }


def status(root, *, webcopy_file=None, source_material='背景', allow_missing=False):
    """Read-only alignment, staleness radar, exact char-count audit and todo report."""
    root = Path(root).absolute()
    wc_path = _resolve_webcopy_path(root, webcopy_file, must_exist=not allow_missing)
    if not s.is_file(wc_path):
        return {'exists': False, 'webcopy_path': str(wc_path)}

    profile_wc = profile_config.load_profile(root)['webcopy']
    source = materials.peek_material(root, source_material)
    src_entries = materials.parse_entries(source['text'])
    src_map = {e['id']: e for e in src_entries}

    wc_text = s.read_bytes(wc_path).decode('utf-8-sig').replace('\r\n', '\n')
    parsed_wc = parse_webcopy(wc_text)
    wc_map = parsed_wc['entry_map']

    state_rel = _sync_state_path(root, wc_path, source_material)
    found_state_rel, sync_state = _read_sync_state(root, state_rel, wc_path, source_material)
    mappings = _entry_mappings(profile_wc)
    coverage = _check_source_coverage(
        src_entries, parsed_wc, mappings,
        merged_entry_rules=profile_wc.get('merged_entry_rules'),
    )

    stale_entries = []
    webcopy_locally_edited = []
    advisories = []
    sync_initialized = sync_state is not None

    if sync_state is not None:
        synced_src = sync_state.get('source_entries') or {}
        synced_wc = sync_state.get('webcopy_entries') or {}
        for se in src_entries:
            sid = se['id']
            targets = _mapped_targets(sid, wc_map, mappings)
            if sid not in synced_src:
                stale_entries.append({
                    'source_id': sid,
                    'title': se['title'],
                    'change': 'added',
                    'affected_webcopy_ids': targets,
                })
            elif synced_src[sid].get('sha256') != se['sha256']:
                stale_entries.append({
                    'source_id': sid,
                    'title': se['title'],
                    'change': 'modified',
                    'affected_webcopy_ids': targets,
                })
        for sid, old_meta in synced_src.items():
            if sid not in src_map:
                stale_entries.append({
                    'source_id': sid,
                    'title': old_meta.get('title', ''),
                    'change': 'removed',
                    'affected_webcopy_ids': _mapped_targets(sid, wc_map, mappings),
                })
        for wid, we in wc_map.items():
            if wid in synced_wc and synced_wc[wid].get('sha256') != we['sha256']:
                webcopy_locally_edited.append({'id': wid, 'title': we['title']})

        core_prefixes = tuple(profile_wc.get('core_experience_prefixes') or _CORE_EXPERIENCE_PREFIXES)
        summary_ids = tuple(profile_wc.get('summary_entry_ids') or SUMMARY_WEBCOPY_IDS)
        if core_prefixes and any(item['source_id'].startswith(core_prefixes) for item in stale_entries):
            targets = [wid for wid in summary_ids if wid in wc_map]
            target_desc = '、'.join(f"{wid} {wc_map[wid]['title']}" for wid in targets) if targets else '综合总结与开放题条目'
            advisories.append({
                'kind': 'summary_review_recommended',
                'targets': targets,
                'message': f'核心经历已变化，更新对应条目后建议同步复核 {target_desc}',
            })

    snippets = parsed_wc['snippets']
    over_limit = [
        {
            'entry_id': sn['entry_id'],
            'entry_title': sn['entry_title'],
            'label': sn['label'],
            'line': sn['start_line'],
            'claimed_limit': sn['claimed_limit'],
            'actual_char_count': sn['char_count'],
            'excess_chars': sn['char_count'] - sn['claimed_limit'],
        }
        for sn in snippets if sn['exceeds_limit']
    ]
    approx_drifts = [
        {
            'entry_id': sn['entry_id'],
            'label': sn['label'],
            'line': sn['start_line'],
            'claimed': sn['claimed_exact'] if sn['claimed_exact'] is not None else sn['claimed_approx'],
            'actual_char_count': sn['char_count'],
            'diff': sn['count_diff'],
        }
        for sn in snippets if sn['count_diff'] is not None and abs(sn['count_diff']) >= 30
    ]

    try:
        wc_rel = wc_path.relative_to(root).as_posix()
    except ValueError:
        wc_rel = str(wc_path)

    return {
        'exists': True,
        'source_material': source_material,
        **_source_version(source),
        'webcopy_path': wc_rel,
        'sync': {
            'initialized': sync_initialized,
            'state_path': found_state_rel,
            'synced_at': sync_state.get('synced_at') if sync_state else None,
            'synced_source_revision': sync_state.get('source_revision') if sync_state else None,
            'synced_source_dirty': sync_state.get('source_dirty') if sync_state else None,
            'synced_source_base_revision': sync_state.get('source_base_revision') if sync_state else None,
            'stale_count': len(stale_entries),
            'stale_entries': stale_entries,
            'webcopy_locally_edited': webcopy_locally_edited,
            'advisories': advisories,
        },
        'coverage': coverage,
        'quality': {
            'format_issues_count': len(parsed_wc['format_issues']),
            'format_issues': parsed_wc['format_issues'],
            'snippet_count': len(snippets),
            'over_limit_count': len(over_limit),
            'over_limit_snippets': over_limit,
            'large_approx_drifts': approx_drifts,
            'todo_count': len(parsed_wc['todos']),
            'todos': parsed_wc['todos'],
        },
    }


def show_snippets(root, *, webcopy_file=None, entry_id=None, max_chars=None):
    """Retrieve copyable fields and snippets by entry ID and/or max character budget."""
    root = Path(root).absolute()
    wc_path = _resolve_webcopy_path(root, webcopy_file, must_exist=True)
    wc_text = s.read_bytes(wc_path).decode('utf-8-sig').replace('\r\n', '\n')
    parsed = parse_webcopy(wc_text)
    wc_map = parsed['entry_map']

    mappings = _entry_mappings(profile_config.load_profile(root)['webcopy'])

    selected_entries = list(parsed['entries'])
    if entry_id is not None:
        if entry_id in wc_map:
            target_ids = [entry_id]
        elif entry_id in mappings:
            target_ids = [wid for wid in mappings[entry_id] if wid in wc_map]
        else:
            raise ValueError(f'unknown webcopy entry: {entry_id}')
        selected_entries = [wc_map[wid] for wid in target_ids]

    items = []
    for entry in selected_entries:
        snippets = list(entry['snippets'])
        if max_chars is not None:
            snippets = [sn for sn in snippets if sn['char_count'] <= max_chars]
            snippets.sort(key=lambda sn: (-sn['char_count'], sn['start_line']))
        if max_chars is not None and not snippets and entry_id is None:
            continue
        items.append({
            'id': entry['id'],
            'chapter': entry['chapter'],
            'title': entry['title'],
            'fields': entry['fields'],
            'snippets': [
                {
                    'label': sn['label'],
                    'question': sn['question'],
                    'char_count': sn['char_count'],
                    'claimed_limit': sn['claimed_limit'],
                    'exceeds_limit': sn['exceeds_limit'],
                    'text': sn['text'],
                }
                for sn in snippets
            ],
        })

    return {
        'webcopy_path': str(wc_path),
        'entry_filter': entry_id,
        'max_chars': max_chars,
        'count': len(items),
        'items': items,
    }


def sync_baseline(root, *, webcopy_file=None, source_material='背景', entries=None, actor='user', note=''):
    """Record or incrementally refresh the sync baseline between formal background and webcopy."""
    if not actor or not str(actor).strip():
        raise ValueError('actor required')
    root = Path(root).absolute()
    with s.lock(root):
        wc_path = _resolve_webcopy_path(root, webcopy_file, must_exist=True)
        profile_wc = profile_config.load_profile(root)['webcopy']
        source = materials.peek_material(root, source_material)
        src_entries = materials.parse_entries(source['text'])
        src_map = {e['id']: e for e in src_entries}
        wc_map = parse_webcopy(s.read_bytes(wc_path).decode('utf-8-sig'))['entry_map']
        state_rel = _sync_state_path(root, wc_path, source_material)
        _, existing = _read_sync_state(root, state_rel, wc_path, source_material)
        mappings = _entry_mappings(profile_wc)
        now = datetime.now(timezone.utc).isoformat()

        if not entries:
            source_entries_state = {
                e['id']: {'title': e['title'], 'sha256': e['sha256']}
                for e in src_entries
            }
            webcopy_entries_state = {
                wid: {'title': we['title'], 'sha256': we['sha256']}
                for wid, we in wc_map.items()
            }
            mode = 'full'
            refreshed = [e['id'] for e in src_entries]
        else:
            mode = 'incremental'
            source_entries_state = dict((existing or {}).get('source_entries') or {})
            webcopy_entries_state = dict((existing or {}).get('webcopy_entries') or {})
            refreshed = []
            for sid in entries:
                if sid in src_map:
                    se = src_map[sid]
                    source_entries_state[sid] = {'title': se['title'], 'sha256': se['sha256']}
                elif sid in source_entries_state:
                    del source_entries_state[sid]
                else:
                    raise ValueError(f'unknown source entry for sync: {sid}')
                for wid in _mapped_targets(sid, wc_map, mappings):
                    we = wc_map[wid]
                    webcopy_entries_state[wid] = {'title': we['title'], 'sha256': we['sha256']}
                refreshed.append(sid)

        state = {
            'format': 'resume-workflow-webcopy-sync/1',
            'source_material': source_material,
            **_source_version(source),
            'webcopy_path': wc_path.relative_to(root).as_posix() if wc_path.is_relative_to(root) else str(wc_path),
            'synced_at': now,
            'actor': actor,
            'note': note,
            'entry_mappings': mappings,
            'source_entries': source_entries_state,
            'webcopy_entries': webcopy_entries_state,
        }
        s.commit(root, {state_rel: s.json_bytes(state)})
        status_after = status(root, webcopy_file=wc_path, source_material=source_material)['sync']

    return {
        'mode': mode,
        'state_path': state_rel,
        'synced_at': now,
        **_source_version(source),
        'refreshed_entries': refreshed,
        'status_after': status_after,
    }
