"""Capture the actual cited inputs; semantic interpretation stays with its author."""
import hashlib
import json
from pathlib import Path
import re
from . import storage as s, materials


def _value_digest(val):
    raw = json.dumps(val, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest(), len(raw)


def section(text, heading):
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.strip() == heading]
    if len(starts) != 1:
        raise ValueError('section missing or ambiguous: ' + heading)
    start = starts[0]
    level = len(heading) - len(heading.lstrip('#'))
    end = len(lines)
    for i in range(start + 1, len(lines)):
        match = re.match(r'^(#+)\s', lines[i])
        if match and len(match[1]) <= level:
            end = i
            break
    return ''.join(lines[start:end])


def value(root, ref, cache=None, *, readonly=False):
    cache = {} if cache is None else cache
    kind = ref['kind']
    if kind == 'material':
        key = ('material_readonly' if readonly else 'material', ref['name'])
        if key not in cache:
            cache[key] = (
                materials.peek_material(root, ref['name'])
                if readonly
                else materials.accept_material(root, ref['name'])
            )
        current = cache[key]
        result = current['text']
    elif kind == 'source':
        key = ('source', ref['path'])
        if key not in cache:
            cache[key] = s.path(root, ref['path']).read_text(encoding='utf-8-sig')
        result = cache[key]
    elif kind == 'job':
        from . import jobs
        key = ('job', ref['id'])
        if key not in cache:
            # open_job only reads the index and falls back to the business files.
            cache[key] = jobs.open_job(root, ref['id'])
        job = cache[key]
        result = {}
        for field in ref.get('fields', ['jd']):
            if field == 'jd':
                if job['jd'] is None:
                    result[field] = None
                    continue
                key = ('source', job['jd'])
                if key not in cache:
                    cache[key] = s.path(root, job['jd']).read_text(encoding='utf-8-sig')
                result[field] = cache[key]
            else:
                item = job
                for part in field.split('.'):
                    if not isinstance(item, dict) or part not in item:
                        raise ValueError('job field missing: ' + field)
                    item = item[part]
                result[field] = item
    elif kind == 'policy':
        from .jobs import business_id
        content = s.read_json(s.path(root, f'岗位/共同条件/{business_id(ref["id"])}.json'))['content']
        result = {key: child for key, child in content.items() if key != 'evidence'}
        result['source_inputs'] = [
            {'ref': entry['ref'], 'value': value(root, entry['ref'], cache, readonly=readonly)}
            for entry in content['evidence']
        ]
    else:
        raise ValueError('unsupported evidence kind: ' + kind)
    if 'section' in ref:
        if not isinstance(result, str):
            raise ValueError('section requires text evidence')
        result = section(result, ref['section'])
    if 'quote' in ref:
        texts = [result] if isinstance(result, str) else list(result.values())
        if not any(isinstance(text, str) and ref['quote'] in text for text in texts):
            raise ValueError('quoted evidence absent: ' + str(ref))
    return result


def capture(root, refs, cache=None):
    """Caller holds storage lock; expected is optional prior consumer evidence."""
    cache = {} if cache is None else cache
    result = []
    for ref in refs:
        current = value(root, ref, cache)
        if 'expected' in ref and current != ref['expected']:
            raise s.Conflict('evidence changed since it was read: ' + str(ref))
        digest, size = _value_digest(current)
        entry = {
            'ref': {k: v for k, v in ref.items() if k != 'expected'},
            'value_sha256': digest,
            'value_bytes': size,
            'encoding': 'sha256-json-v1',
        }
        if ref['kind'] == 'material':
            entry['material_revision'] = cache[('material', ref['name'])]['revision']
        result.append(entry)
    return result


def changes(root, captured, cache=None):
    cache = {} if cache is None else cache
    result = []
    for entry in captured:
        try:
            current = value(root, entry['ref'], cache, readonly=True)
            if 'value_sha256' in entry:
                current_digest, _ = _value_digest(current)
                changed = current_digest != entry['value_sha256']
            else:
                changed = current != entry['value']
            if changed:
                result.append({'ref': entry['ref'], 'reason': 'cited input changed'})
        except (OSError, ValueError) as exc:
            result.append({'ref': entry['ref'], 'reason': str(exc)})
    return result


def _compact_entries(entries):
    out = []
    changed = 0
    for entry in entries:
        if isinstance(entry, dict) and 'value' in entry and 'value_sha256' not in entry:
            digest, size = _value_digest(entry['value'])
            ne = {
                'ref': entry['ref'],
                'value_sha256': digest,
                'value_bytes': size,
                'encoding': 'sha256-json-v1',
            }
            if 'material_revision' in entry:
                ne['material_revision'] = entry['material_revision']
            out.append(ne)
            changed += 1
        else:
            out.append(entry)
    return out, changed


def _compact_object(root, obj, cache):
    """Return (new_obj, count_compacted) after verifying equivalence on every evidence list."""
    compacted_total = 0

    def _transform_list(ev_list):
        nonlocal compacted_total
        if not isinstance(ev_list, list):
            return ev_list
        new_list, cnt = _compact_entries(ev_list)
        if cnt:
            before_res = changes(root, ev_list, cache)
            after_res = changes(root, new_list, cache)
            if before_res != after_res:
                raise ValueError(
                    f'compaction equivalence check failed: before={before_res!r}, after={after_res!r}')
            compacted_total += cnt
            return new_list
        return ev_list

    new_obj = dict(obj)
    if 'evidence' in new_obj:
        new_obj['evidence'] = _transform_list(new_obj['evidence'])
    if isinstance(new_obj.get('content'), dict) and 'evidence' in new_obj['content']:
        content = dict(new_obj['content'])
        content['evidence'] = _transform_list(content['evidence'])
        new_obj['content'] = content
    for section_key in ('events', 'comparisons', 'selections'):
        if isinstance(new_obj.get(section_key), list):
            items = []
            for item in new_obj[section_key]:
                if isinstance(item, dict) and 'evidence' in item:
                    items.append({**item, 'evidence': _transform_list(item['evidence'])})
                else:
                    items.append(item)
            new_obj[section_key] = items
    return new_obj, compacted_total


def compact_workspace(root, *, dry_run=True):
    """Convert legacy inline `value` evidence blobs into sha256 digests with strict equivalence check."""
    root = Path(root).absolute()
    candidates = []
    for pattern in (
        '筛选/*/记录.json',
        '筛选/*/事件/*.json',
        '业务记录/*/当前.json',
        '岗位/共同条件/*.json',
        '资料补充/*.json',
    ):
        for p in sorted(s.path(root, '.').glob(pattern)):
            if p.is_file():
                candidates.append(p)

    files_compacted = 0
    entries_compacted = 0
    bytes_before = 0
    bytes_after = 0
    cache = {}

    def _run_pass():
        nonlocal files_compacted, entries_compacted, bytes_before, bytes_after
        for p in candidates:
            rel = p.relative_to(root).as_posix()
            raw_bytes = s.read_bytes(p)
            sz = len(raw_bytes)
            bytes_before += sz
            if b'"value"' not in raw_bytes or b'"evidence"' not in raw_bytes:
                bytes_after += sz
                continue
            obj = json.loads(raw_bytes.decode('utf-8-sig'))
            new_obj, cnt = _compact_object(root, obj, cache)
            if cnt == 0:
                bytes_after += sz
                continue
            new_bytes = s.json_bytes(new_obj)
            files_compacted += 1
            entries_compacted += cnt
            bytes_after += len(new_bytes)
            if not dry_run:
                s.commit(root, {rel: new_bytes}, {rel: raw_bytes})

    if dry_run:
        _run_pass()
    else:
        with s.lock(root):
            _run_pass()

    ratio = round(bytes_before / bytes_after, 2) if bytes_after else 1.0
    return {
        'mode': 'dry-run' if dry_run else 'applied',
        'files_scanned': len(candidates),
        'files_compacted': files_compacted,
        'entries_compacted': entries_compacted,
        'bytes_before': bytes_before,
        'bytes_after': bytes_after,
        'bytes_saved': bytes_before - bytes_after,
        'compression_ratio': ratio,
        'equivalence_verified': True,
    }
