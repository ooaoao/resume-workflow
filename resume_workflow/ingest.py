"""Import a reviewed standardized job package without changing its originals."""
import json
import re
import sqlite3
from pathlib import Path

import yaml
from yaml.constructor import ConstructorError

from . import index_db, jobs, storage as s


def _default_schema():
    cfg_path = Path(__file__).resolve().parent / 'config' / 'ingest_schema.json'
    return json.loads(cfg_path.read_text(encoding='utf-8'))


_DEFAULT_SCHEMA = _default_schema()
JD_STATUSES = tuple(_DEFAULT_SCHEMA['jd_statuses'])


def _compile_header_re(headers):
    escaped = '|'.join(re.escape(h) for h in headers)
    return re.compile(
        r'^\s*(?:【\s*(' + escaped + r')\s*】'
        r'|\[\s*(' + escaped + r')\s*\]'
        r'|(' + escaped + r'))\s*[:：]?\s*$'
    )


def _load_package_schema(source):
    schema = {
        'completeness_fields': list(_DEFAULT_SCHEMA['completeness_fields']),
        'completeness_map': dict(_DEFAULT_SCHEMA['completeness_map']),
        'missing_fields_ignore': {x.casefold() for x in _DEFAULT_SCHEMA['missing_fields_ignore']},
        'known_section_headers': list(_DEFAULT_SCHEMA['known_section_headers']),
        'field_aliases': {k: list(v) for k, v in _DEFAULT_SCHEMA['field_aliases'].items()},
    }
    override_file = source / 'ingest_mapping.json'
    if override_file.is_file():
        override = s.read_json(override_file)
        if not isinstance(override, dict):
            raise ValueError(f'{override_file}: mapping object required')
        for key in ('completeness_fields', 'known_section_headers'):
            if key in override:
                vals = override[key]
                if not isinstance(vals, list) or not all(isinstance(v, str) and v.strip() for v in vals):
                    raise ValueError(f'{override_file}: {key} must be list of non-empty strings')
                for v in vals:
                    if v not in schema[key]:
                        schema[key].append(v)
        if 'completeness_map' in override:
            cmap = override['completeness_map']
            if not isinstance(cmap, dict):
                raise ValueError(f'{override_file}: completeness_map must be object')
            for raw_k, target in cmap.items():
                if target not in JD_STATUSES:
                    raise ValueError(f'{override_file}: completeness_map target must be one of {JD_STATUSES}')
                schema['completeness_map'][str(raw_k).strip().casefold()] = target
        if 'field_aliases' in override:
            fmap = override['field_aliases']
            if not isinstance(fmap, dict):
                raise ValueError(f'{override_file}: field_aliases must be object')
            for target_key, aliases in fmap.items():
                if not isinstance(aliases, list) or not all(isinstance(a, str) and a.strip() for a in aliases):
                    raise ValueError(f'{override_file}: aliases for {target_key} must be strings')
                existing = schema['field_aliases'].setdefault(target_key, [])
                for alias in aliases:
                    if alias not in existing:
                        existing.append(alias)
    schema['header_re'] = _compile_header_re(schema['known_section_headers'])
    return schema


class UniqueLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise ConstructorError(
                'mapping', node.start_mark, f'duplicate key {key}',
                key_node.start_mark)
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


def _front_matter(path):
    text = path.read_text(encoding='utf-8-sig')
    if not text.startswith('---\n'):
        raise ValueError(f'{path}: YAML front matter required')
    parts = text.split('---\n', 2)
    if len(parts) != 3:
        raise ValueError(f'{path}: unterminated YAML front matter')
    data = yaml.load(parts[1], Loader=UniqueLoader)
    if not isinstance(data, dict):
        raise ValueError(f'{path}: front matter must be a mapping')
    return data


def _normalize(value):
    return re.sub(r'\s+', '', str(value))


def _clean_missing_fields(raw_missing, ignore_values=None):
    ignore = ignore_values if ignore_values is not None else {'none', 'null', ''}
    if raw_missing is None:
        return []
    if isinstance(raw_missing, str):
        items = [raw_missing]
    elif isinstance(raw_missing, list):
        items = raw_missing
    else:
        raise ValueError(f'missing_fields must be a list or string, got {type(raw_missing).__name__}')
    cleaned = []
    for item in items:
        text = str(item).strip()
        if not text or text.casefold() in ignore:
            continue
        cleaned.append(text)
    return cleaned


def _align_description(raw, vis, header_re=None):
    """Align raw_description strictly against source_visible_text without fuzzy matching."""
    header_re = header_re or _compile_header_re(_DEFAULT_SCHEMA['known_section_headers'])
    norm_vis = _normalize(vis)
    if raw in vis or _normalize(raw) in norm_vis:
        return {'mode': 'contiguous', 'matched_segments': 1}
    headers = []
    segments = []
    current_lines = []
    for line in raw.splitlines():
        match = header_re.match(line)
        if match:
            segment = '\n'.join(current_lines).strip()
            if segment:
                segments.append(segment)
            current_lines = []
            headers.append(next(g for g in match.groups() if g is not None))
        else:
            current_lines.append(line)
    tail = '\n'.join(current_lines).strip()
    if tail:
        segments.append(tail)
    if headers and segments:
        unmatched = [seg for seg in segments if _normalize(seg) not in norm_vis]
        if not unmatched:
            return {
                'mode': 'section-split-exact',
                'matched_segments': len(segments),
                'raw_headers': headers,
            }
        preview = unmatched[0][:80].replace('\n', '\\n')
        raise ValueError(
            f'raw_description section segment not present in source_visible_text: {preview!r}')
    preview = raw[:80].replace('\n', '\\n')
    raise ValueError(
        f'raw_description is not present in source_visible_text: {preview!r}')


def _resolve_completeness(data, explicit_jd_status, schema=None):
    """Map per-job completeness declarations and preserve any conflict."""
    schema = schema or _load_package_schema(Path('.'))
    if explicit_jd_status is not None and explicit_jd_status not in JD_STATUSES:
        raise ValueError(
            f'jd_status must be one of {JD_STATUSES}, got {explicit_jd_status!r}')
    missing_fields = _clean_missing_fields(data.get('missing_fields'), schema['missing_fields_ignore'])
    declared_field = None
    declared_raw = None
    for field in schema['completeness_fields']:
        val = data.get(field)
        if val is not None and str(val).strip():
            declared_field = field
            declared_raw = str(val).strip()
            break
    declared = None
    if declared_raw is not None:
        key = declared_raw.casefold()
        cmap = {str(k).casefold(): v for k, v in schema['completeness_map'].items()}
        if key not in cmap:
            raise ValueError(
                f'unsupported completeness value in {declared_field}: {declared_raw!r}')
        declared = cmap[key]

    conflict = None
    if declared is not None:
        resolved = declared
        basis = f'per-job {declared_field}={declared_raw!r}'
    elif explicit_jd_status is not None:
        resolved = explicit_jd_status
        basis = 'cli-explicit-fallback (no per-job declaration in package)'
    elif missing_fields:
        resolved = '部分'
        basis = f'inferred 部分 from non-empty missing_fields={missing_fields}'
    else:
        resolved = 'UNKNOWN'
        basis = 'no per-job completeness declaration in package'

    if resolved == '全文' and missing_fields:
        conflict = {
            'declared': resolved,
            'declared_field': declared_field or '--jd-status',
            'missing_fields': missing_fields,
            'resolution': 'downgraded to 部分 due to non-empty missing_fields',
        }
        source = f'{declared_field}={declared_raw!r}' if declared is not None else basis
        basis = f'{source} with missing_fields={missing_fields}'
        resolved = '部分'

    if declared is not None and explicit_jd_status is not None and explicit_jd_status != resolved:
        resolution = 'kept per-job declaration; CLI --jd-status did not override'
        if conflict:
            resolution = f"{conflict['resolution']}. {resolution}"
        conflict = {
            **(conflict or {}),
            'per_job': resolved,
            'declared_field': declared_field,
            'explicit_cli': explicit_jd_status,
            'missing_fields': missing_fields,
            'resolution': resolution,
        }

    return {
        'jd_status': resolved,
        'missing_fields': missing_fields,
        'basis': basis,
        'conflict': conflict,
    }


def _discover(source):
    files = sorted((source / 'jobs').glob('*.md'))
    if not files:
        raise ValueError(f'{source}: jobs/*.md not found')
    by_id = {}
    ordered = []
    parse_errors = []
    for path in files:
        try:
            data = _front_matter(path)
        except (OSError, ValueError, ConstructorError, yaml.YAMLError) as exc:
            parse_errors.append((path, str(exc)))
            continue
        job_id = data.get('job_id')
        if not isinstance(job_id, str) or not job_id.strip():
            parse_errors.append((path, 'missing required non-empty string field job_id'))
            continue
        by_id.setdefault(job_id, []).append((path, data))
        ordered.append((path, data))
    return by_id, ordered, parse_errors


def _select(source, ids_file):
    by_id, ordered, parse_errors = _discover(source)
    if ids_file is None:
        issues = [f'{path}: {err}' for path, err in parse_errors]
        for job_id, entries in by_id.items():
            if len(entries) > 1:
                paths = ', '.join(str(p) for p, _ in entries)
                issues.append(f'duplicate job_id {job_id}: {paths}')
        if issues:
            raise ValueError(f'{source}: batch identity check failed:\n' + '\n'.join(issues))
        return ordered

    selected = s.read_json(ids_file)
    if not isinstance(selected, list) or not all(isinstance(item, str) and item for item in selected):
        raise ValueError(f'{ids_file}: JSON array of job_id strings required')
    seen_sel = set()
    dup_sel = []
    for job_id in selected:
        if job_id in seen_sel and job_id not in dup_sel:
            dup_sel.append(job_id)
        seen_sel.add(job_id)
    if dup_sel:
        raise ValueError(f'{ids_file}: duplicate selected job_id(s): {", ".join(dup_sel)}')

    missing = [job_id for job_id in selected if job_id not in by_id]
    if missing:
        msg = f'{ids_file}: unknown job_id(s): {", ".join(missing)}'
        if parse_errors:
            msg += '; unreadable job files: ' + ', '.join(f'{p}: {e}' for p, e in parse_errors)
        raise ValueError(msg)

    dup_src = {job_id: [str(p) for p, _ in by_id[job_id]] for job_id in selected if len(by_id[job_id]) > 1}
    if dup_src:
        detail = '; '.join(f'{jid}: {", ".join(paths)}' for jid, paths in dup_src.items())
        raise ValueError(f'{ids_file}: ambiguous duplicate job_id(s) in source: {detail}')

    return [by_id[job_id][0] for job_id in selected]


def _alias_value(data, aliases, default=None):
    for key in aliases:
        if key in data and data.get(key) is not None:
            return data.get(key)
    return default


def _validate_record(path, data, explicit_jd_status, schema=None):
    required = (
        'job_id', 'job_title', 'company', 'source_url',
        'raw_description', 'source_visible_text',
    )
    missing = [key for key in required if not isinstance(data.get(key), str) or not data[key].strip()]
    if missing:
        raise ValueError(f'fields {", ".join(missing)}: missing required text fields')
    if not data['source_url'].startswith('https://'):
        raise ValueError('field source_url: HTTPS source_url required')
    alignment = _align_description(
        data['raw_description'],
        data['source_visible_text'],
        header_re=schema['header_re'] if schema else None,
    )
    completeness = _resolve_completeness(data, explicit_jd_status, schema=schema)
    return alignment, completeness


def _validate_selected(selected, explicit_jd_status, schema=None):
    validated = []
    errors = []
    for path, data in selected:
        try:
            alignment, completeness = _validate_record(path, data, explicit_jd_status, schema=schema)
            validated.append((path, data, alignment, completeness))
        except ValueError as exc:
            errors.append(f'job_id={data.get("job_id")} ({path}): {exc}')
    if errors:
        raise ValueError('ingest validation failed:\n' + '\n'.join(errors))
    return validated


def standardized(root, source, ids_file=None, id_prefix='', actor='standardized-ingest',
                 jd_status=None):
    """Import standardized Markdown jobs and retain every source field in legacy."""
    if not actor:
        raise ValueError('ingest actor required')
    if jd_status is not None and jd_status not in JD_STATUSES:
        raise ValueError(f'jd_status must be one of {JD_STATUSES}, got {jd_status!r}')
    source = Path(source).absolute()
    if not source.is_dir():
        raise ValueError(f'{source}: standardized source directory required')
    root = Path(root).absolute()
    schema = _load_package_schema(source)
    selected = _select(source, ids_file)
    validated = _validate_selected(selected, jd_status, schema=schema)
    imported = []
    conflicts = []
    job_units = []
    batch_items = []
    seen_in_batch = {}
    with s.lock(root):
        for path, data, alignment, completeness in validated:
            job_id = id_prefix + data['job_id']
            raw_batch = data.get('batch')
            batch_name = (
                str(raw_batch).strip()
                if isinstance(raw_batch, str) and str(raw_batch).strip()
                else source.name
            )
            metadata = dict(data)
            cohort_val = _alias_value(data, schema['field_aliases'].get('cohort', ['cohort_year', 'cohort']))
            batch_status_val = _alias_value(
                data, schema['field_aliases'].get('batch_status', ['campaign_status', 'batch_status']), default='unknown')
            ingest_info = {
                'pipeline': 'standardized-package',
                'actor': actor,
                'source_package': str(source),
                'source_file': str(path),
                'source_format': 'YAML front matter + Markdown',
                'source_identity_field': 'job_id',
                'text_alignment': alignment,
                'jd_status_source': completeness['basis'],
                'jd_status_basis': (
                    'source_visible_text and raw_description from the standardized capture; '
                    'hidden or official webpage completeness is not independently asserted'),
                'structured_field_status': (
                    'machine-extracted fields remain prompts and require semantic review '
                    'against raw_description/source_visible_text'),
            }
            if completeness['conflict'] is not None:
                ingest_info['completeness_conflict'] = completeness['conflict']
                conflicts.append({'id': job_id, **completeness['conflict']})
            metadata.update({
                'code': data['job_id'],
                'eligibility': 'UNKNOWN',
                'jd_status': completeness['jd_status'],
                'jd_missing_fields': completeness['missing_fields'],
                'cohort': cohort_val,
                'batch_status': batch_status_val,
                'ingest': ingest_info,
            })
            row, base, text, job_changes, existed = jobs.stage_import_job(
                root, job_id, path, metadata, resume_existing=True, batch=batch_name,
            )
            if job_id in seen_in_batch:
                if seen_in_batch[job_id] != job_changes:
                    raise ValueError('duplicate batch job identity/content conflict: ' + job_id)
            else:
                seen_in_batch[job_id] = job_changes
                if not existed:
                    job_units.append(job_changes)
                batch_items.append({
                    'job_row': row,
                    'rel_dir': base,
                    'json_rel': f'{base}/岗位.json',
                    'jd_text': text,
                })
            entry = {
                'id': job_id,
                'source_job_id': data['job_id'],
                'title': data['job_title'],
                'cohort_year': cohort_val,
                'campaign_status': batch_status_val,
                'locations': data.get('locations'),
                'existed': existed,
                'jd': row['jd'],
                'jd_status': row['jd_status'],
                'missing_fields': completeness['missing_fields'],
                'text_alignment': alignment,
            }
            if completeness['conflict'] is not None:
                entry['completeness_conflict'] = completeness['conflict']
            imported.append(entry)
        if job_units:
            jobs.commit_job_units(root, job_units)
        index_result = {}
        try:
            if batch_items and s.is_file(index_db.db_path(root)):
                index_db.upsert_jobs_batch(root, batch_items)
        except (sqlite3.Error, OSError, ValueError) as exc:
            warning = f'岗位已入库，索引同步失败（{type(exc).__name__}）。可稍后运行 `index rebuild`。'
            try:
                index_db.mark_stale(root, reason=f'standardized ingest: {type(exc).__name__}')
            except (OSError, ValueError) as marker_exc:
                warning += f'索引失效标记写入失败（{type(marker_exc).__name__}）。'
            index_result['index_sync_warning'] = warning
    return {
        'source': str(source),
        'id_prefix': id_prefix,
        'count': len(imported),
        'created': sum(not row['existed'] for row in imported),
        'reused': sum(row['existed'] for row in imported),
        'completeness_conflicts': conflicts,
        'jobs': imported,
        **index_result,
    }
