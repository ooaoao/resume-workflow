"""在同一笔可恢复事务内迁移任务修订及其交付副本。"""
from collections import Counter, defaultdict
from contextlib import nullcontext
import json
from pathlib import Path

from . import archive_fonts, assets, recovery, render, storage as s


MIN_HTML_BYTES = 5 * 1024 * 1024
_STAGES = (('html_binding.json', False), ('pdf_binding.json', True),
           ('审查/content-page.json', False), ('审查/pdf.json', True), ('登记.json', True))


def _workspaces(root, include_sources):
    yield root, False
    if include_sources:
        for entry in sorted(s.path(root, '来源保存').glob('*')):
            source = s.path(root, entry.relative_to(root))
            data = s.path(source, 'data')
            if s.is_dir(data):
                yield data, False
            elif s.is_dir(source):
                loose = not any(s.is_dir(s.path(source, name)) for name in ('任务', '交付'))
                yield source, loose


def _groups(data, loose):
    groups = defaultdict(list)
    if loose:
        # 兼容尚未登记为来源快照的独立归档目录。
        markers = (marker for pattern in ('resume.html', 'content.json', '资源')
                   for marker in data.rglob(pattern))
        for folder in sorted({s.path(data, marker.relative_to(data)).parent for marker in markers}):
            groups[folder.parent.name, folder.relative_to(data).as_posix()].append(folder)
    else:
        for pattern, delivery in (('任务/*/版本/*', False), ('交付/*/*', True)):
            for member in sorted(data.glob(pattern)):
                folder = s.path(data, member.relative_to(data))
                if s.is_dir(folder):
                    task = folder.parent.name if delivery else folder.parent.parent.name
                    groups[task, folder.name].append(folder)
    return groups


def _resources(folder):
    directory = s.path(folder, '资源')
    paths = set()
    if s.is_dir(directory):
        for member in directory.rglob('*'):
            if member.suffix.lower() in assets.ALLOWED_EXTS:
                member = s.path(folder, member.relative_to(folder))
                if s.is_file(member):
                    paths.add(member)
    content = s.path(folder, 'content.json')
    if s.is_file(content):
        for name in s.read_json(content).get('resources', {}).values():
            if not assets.is_pool_path(name):
                member = s.path(folder, name)
                if member.suffix.lower() in assets.ALLOWED_EXTS and not s.is_file(member):
                    raise ValueError(f'缺少声明的资源：{name}')
    return sorted(paths)


def _declarations(data, folder, task, revision, expected):
    """每份声明均与实际文件比较，包括独审报告本身。"""
    current = {}
    rows = {}
    delivered = folder.relative_to(data).parts[:1] == ('交付',)
    has_pdf = any(s.exists(s.path(folder, name)) for name in ('resume.pdf', 'pdf_check.json', 'pdf_preview.png'))
    has_html_artifacts = any(s.exists(s.path(folder, name))
                               for name in ('html_check.json', 'html_dom.json', 'html_preview.png'))
    locked = (delivered or has_pdf or has_html_artifacts or s.exists(s.path(folder, '审查'))
              or s.is_dir(s.path(data, Path('交付') / task / revision)))
    required = set()
    if locked:
        required.add('html_binding.json')
    if has_pdf:
        required.add('pdf_binding.json')
    if delivered:
        required.add('登记.json')
    for name, pdf in _STAGES:
        file = s.path(folder, name)
        if not s.is_file(file):
            if name in required:
                raise ValueError(f'缺少归档声明：{name}')
            continue
        raw = s.read_bytes(file)
        row = json.loads(raw)
        if not current and s.read_json(s.path(folder, '作品.json'))['revision'] != revision:
            raise ValueError('作品清单修订号不匹配')
        if pdf not in current:
            current[pdf] = render.folder_binding(data, folder, task, revision, pdf=pdf)
        bound = row if name.endswith('_binding.json') else row['binding']
        if bound != current[pdf]:
            keys = set(bound['files']) | set(current[pdf]['files'])
            changed = [key for key in sorted(keys) if bound['files'].get(key) != current[pdf]['files'].get(key)]
            raise ValueError(f'{name} 绑定不匹配：' + ', '.join(changed or ['task/revision']))
        if name.startswith('审查/'):
            report_path = s.path(folder, row['report'])
            report = s.read_bytes(report_path)
            if render.digest(report) != row['report_digest']:
                raise ValueError(f'{name} 审查报告摘要不匹配')
            expected[report_path] = report
        if name == '登记.json' and (row['task'], row['revision'], row['path']) != (
                task, revision, folder.relative_to(data).as_posix()):
            raise ValueError('交付登记路径或修订不匹配')
        rows[name] = (raw, row)
        expected[file] = raw
    for binding in current.values():
        for rel, digest in binding['files'].items():
            path = assets.resolve_asset(data, folder, rel)
            if path not in expected:
                expected[path] = s.read_bytes(path)
            if render.digest(expected[path]) != digest:
                raise ValueError(f'{rel} 在绑定核验期间发生变化')
    return rows


def _plan_folder(data, folder, declarations, resources, html_cache, expected):
    changes = {}
    pooled = {}
    moved = {}
    audit_files = {}
    originals = {}
    html = s.path(folder, 'resume.html')
    if s.is_file(html) and (resources or s.stat_path(html).st_size > MIN_HTML_BYTES):
        raw = s.read_bytes(html)
        after = raw
        if len(raw) > MIN_HTML_BYTES:
            digest = render.digest(raw)
            if digest not in html_cache:
                html_cache[digest] = archive_fonts.compact_html(raw)
            after = html_cache[digest] or raw
        if resources:
            # 内嵌精确匹配的本地 URL，使任务与交付副本在不同目录深度仍逐字节一致。
            targets = {src.relative_to(folder).as_posix(): expected[src] for src in resources}
            after, kept = archive_fonts.rewrite_local_urls(after, targets)
            resources = {src: key for src, key in resources.items()
                         if src.relative_to(folder).as_posix() not in kept}
        if after != raw:
            changes['resume.html'] = after
            originals['resume.html'] = raw

    content_path = s.path(folder, 'content.json')
    content_raw = s.raw(content_path)
    content = json.loads(content_raw) if content_raw is not None else {}
    for src, key in resources.items():
        rel = src.relative_to(folder).as_posix()
        payload = s.read_bytes(src)
        if assets.pool_key(payload, src.suffix) != key:
            raise ValueError(f'盘点后资源发生变化：{rel}')
        target = s.path(data, key)
        existing = s.raw(target)
        if existing is not None and existing != payload:
            raise ValueError(f'资产池摘要冲突：{key}')
        pooled[target] = payload
        if target in expected and expected[target] != existing:
            raise ValueError(f'资产池在校验后发生变化：{key}')
        expected[target] = existing
        originals[rel] = payload
        changes[rel] = None
        moved[rel] = key
    if moved:
        refs = content.get('resources', {})
        updated = {key: resources.get(assets.resolve_asset(data, folder, value), value)
                   for key, value in refs.items()}
        if refs != updated:
            content['resources'] = updated
            changes['content.json'] = s.json_bytes(content)
            originals['content.json'] = content_raw

    if not changes:
        return {}, {}, 0, 0

    for name, (original, row) in declarations.items():
        bound = row if name.endswith('_binding.json') else row['binding']
        files = bound['files']
        for rel, data_after in changes.items():
            if rel in files:
                if render.digest(originals[rel]) != files[rel]:
                    raise ValueError(f'{rel} 在校验后发生变化')
                if data_after is not None:
                    files[rel] = render.digest(data_after)
        for rel, pool in moved.items():
            if rel in files:
                del files[rel]
                files[pool] = Path(pool).stem
        changes[name] = s.json_bytes(row)
        originals[name] = original

    for rel, after in changes.items():
        before = originals[rel]
        audit_files[rel] = {'before_sha256': render.digest(before), 'before_bytes': len(before),
                            'after_sha256': render.digest(after) if after is not None else None}
        if rel in moved:
            audit_files[rel]['pool_path'] = moved[rel]
    audit_path = s.path(folder, 'compaction_audit.json')
    originals[audit_path.name] = s.raw(audit_path)
    audit = (json.loads(originals[audit_path.name]) if originals[audit_path.name] is not None
             else {'events': [], 'pooled_resources': {}})
    audit['events'].append({'files': audit_files})
    audit['pooled_resources'].update(moved)
    changes[audit_path.name] = s.json_bytes(audit)
    paths = {s.path(folder, rel): after for rel, after in changes.items()}
    for rel, before in originals.items():
        path = s.path(folder, rel)
        if path in expected and expected[path] != before:
            raise ValueError(f'{rel} 在校验后发生变化')
        expected[path] = before
    return paths, pooled, int('resume.html' in changes), len(moved)


def _is_protected_snapshot(path):
    return any(s.exists(s.path(path, marker)) for marker in ('.snapshot.json', '.checkpoint.json', '登记.json'))


def _registered_source(data, root):
    if _is_protected_snapshot(data):
        return True
    if data != root:
        for parent in data.parents:
            if _is_protected_snapshot(parent):
                return True
            if parent == root:
                break
    return False


def _compact_workspace(root, data, loose, result, read_only):
    dry_run = result['dry_run']
    groups = _groups(data, loose)
    inventory = {}
    counts = Counter()
    invalid = {}
    for group, folders in groups.items():
        for folder in folders:
            try:
                inventory[folder] = {}
                for member in _resources(folder):
                    key = assets.pool_key(s.read_bytes(member), member.suffix)
                    inventory[folder][member] = key
                    counts[key] += 1
            except (ValueError, OSError, TypeError, AttributeError) as exc:
                invalid[group] = str(exc)

    planned_pool = set()
    for group, folders in groups.items():
        task, revision = group
        label = [folder.relative_to(root).as_posix() for folder in folders]
        try:
            if group in invalid:
                raise ValueError(invalid[group])
            expected = {}
            records = [_declarations(data, folder, task, revision, expected) for folder in folders]
            if len(records) == 2 and '登记.json' in records[1]:
                if ('pdf_binding.json' not in records[0] or
                        records[0]['pdf_binding.json'][1] != records[1]['登记.json'][1]['binding']):
                    raise ValueError('交付登记与任务 PDF 绑定不一致')
            changes, pool, html_cache = {}, {}, {}
            html_count = resource_count = 0
            for folder, rows in zip(folders, records):
                declared = set()
                for name in ('html_binding.json', 'pdf_binding.json', '登记.json'):
                    if name in rows:
                        record = rows[name][1]
                        declared.update(record.get('binding', record)['files'])
                duplicates = {src: key for src, key in inventory[folder].items()
                              if src.relative_to(folder).as_posix() in declared
                              and (counts[key] > 1 or s.is_file(s.path(data, key)))}
                local, staged, html, resources = _plan_folder(data, folder, rows, duplicates, html_cache, expected)
                changes.update(local)
                pool.update(staged)
                html_count += html
                resource_count += resources
            if not changes:
                continue
            if read_only:
                result['skipped'].append({'paths': label, 'reason': '已登记的原始来源快照保持只读',
                                          'html_files': html_count, 'resource_files': resource_count})
                continue
            changes.update(pool)
            saved = sum(len(expected[path] or b'') - len(raw or b'')
                        for path, raw in changes.items() if not (dry_run and path in planned_pool))
            if not dry_run:
                recovery.assert_ready(data)
                s.commit(data, {path.relative_to(data).as_posix(): raw for path, raw in changes.items()},
                         expected={path.relative_to(data).as_posix(): raw for path, raw in expected.items()})
                result['applied_groups'] += 1
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            result['errors'].append({'paths': label, 'error': str(exc)})
            result['skipped'].append({'paths': label, 'reason': str(exc)})
            continue
        planned_pool.update(pool)
        result['estimated_saved_bytes'] += saved
        result['html_files'] += html_count
        result['resource_files'] += resource_count


def compact_archive(root, *, dry_run=True, include_sources=False):
    root = Path(root).absolute()
    result = {'dry_run': dry_run, 'html_files': 0, 'resource_files': 0, 'optimized_files': 0,
              'estimated_saved_bytes': 0, 'applied_groups': 0, 'skipped': [], 'errors': []}
    if not dry_run and _is_protected_snapshot(root):
        raise ValueError('快照、备份或检查点目录禁止执行 --apply')
    with nullcontext() if dry_run else s.lock(root):
        for data, loose in _workspaces(root, include_sources):
            read_only = _registered_source(data, root)
            lock_source = data != root and not dry_run and not read_only
            try:
                with s.lock(data) if lock_source else nullcontext():
                    read_only = read_only or _registered_source(data, root)
                    if not dry_run and not read_only:
                        recovery.assert_ready(data)
                    _compact_workspace(root, data, loose, result, read_only)
            except (ValueError, OSError) as exc:
                paths = [data.relative_to(root).as_posix()]
                result['errors'].append({'paths': paths, 'error': str(exc)})
                result['skipped'].append({'paths': paths, 'reason': str(exc)})
                if data == root:
                    break
    result['optimized_files'] = result['html_files'] + result['resource_files']
    result['status'] = 'conflict' if result['errors'] else 'ok'
    return result
