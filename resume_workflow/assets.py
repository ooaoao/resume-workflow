"""Content-addressed binary asset pool, optional font subsetting, and workspace asset compaction."""
import hashlib
import importlib.util
import io
import os
import re
from pathlib import Path

from . import storage as s

POOL_DIR = '资产池'
ALLOWED_EXTS = frozenset(('.ttf', '.otf', '.woff2', '.jpg', '.jpeg', '.png'))


def is_pool_path(relative):
    if not isinstance(relative, str) or not relative.strip():
        return False
    norm = relative.replace('\\', '/')
    if norm.startswith('/') or '..' in Path(norm).parts or ':' in norm:
        return False
    return norm.startswith(POOL_DIR + '/')


def pool_key(data, suffix):
    ext = str(suffix or '').lower()
    if ext not in ALLOWED_EXTS and not re.fullmatch(r'\.[a-z0-9]{1,8}', ext):
        raise ValueError(f'unsupported asset extension: {suffix!r}')
    digest = hashlib.sha256(data).hexdigest()
    return f'{POOL_DIR}/{digest}{ext}'


def stage_asset(root, source_path):
    """Read source asset safely and return (pool_rel, bytes_to_write_or_None)."""
    root = Path(root).absolute()
    src = Path(source_path)
    s.path(src.parent, src.name)
    raw = s.read_bytes(src)
    rel = pool_key(raw, src.suffix)
    dest = s.path(root, rel)
    if s.is_file(dest):
        existing = s.read_bytes(dest)
        if existing != raw:
            raise s.Conflict('asset pool hash collision: ' + rel)
        return rel, None
    return rel, raw


def resolve_asset(root, folder, relative):
    root = Path(root).absolute()
    folder = Path(folder)
    if is_pool_path(relative):
        return s.path(root, relative.replace('\\', '/'))
    return s.path(folder, relative)


def relative_from_root(root, folder, relative):
    root = Path(root).absolute()
    if is_pool_path(relative):
        return relative.replace('\\', '/')
    return s.path(folder, relative).relative_to(root).as_posix()


def font_subset_capability():
    try:
        if importlib.util.find_spec('fontTools') is None:
            return {'available': False, 'backend': None}
        spec = importlib.util.find_spec('fontTools.subset')
    except ModuleNotFoundError:
        spec = None
    available = spec is not None
    return {'available': available, 'backend': 'fontTools' if available else None}


def collect_subset_chars(text):
    chars = set(str(text or ''))
    # 保留基础 ASCII 可见字符与常见中文标点，避免字形回退异常
    chars.update(chr(code) for code in range(32, 127))
    chars.update('，。、；：？！“”‘’（）【】《》—–·｜…％０１２３４５６７８９/%+-.,:;?!()[] ')
    return ''.join(sorted(chars))


def subset_font_bytes_detailed(font_bytes, text, expected_name=None):
    """Subset font bytes via optional fontTools and return (bytes, did_subset, failure_reason_or_None)."""
    if not isinstance(font_bytes, (bytes, bytearray)) or not font_bytes:
        return font_bytes, False, 'empty_font'
    if not font_subset_capability()['available']:
        return font_bytes, False, 'fonttools_unavailable'
    try:
        import pymupdf
        from fontTools import subset as ft_subset
        from fontTools.ttLib import TTFont

        from .presentation import font_identity_norm

        orig_name = pymupdf.Font(fontbuffer=font_bytes).name
        target_name = expected_name or orig_name
        chars = collect_subset_chars(text)
        options = ft_subset.Options(
            name_IDs=['*'],
            name_legacy=True,
            name_languages=['*'],
            layout_features=['*'],
            notdef_outline=True,
            glyph_names=False,
        )
        font = TTFont(io.BytesIO(font_bytes))
        subsetter = ft_subset.Subsetter(options=options)
        subsetter.populate(text=chars)
        subsetter.subset(font)
        out = io.BytesIO()
        font.save(out)
        sub_bytes = out.getvalue()
        if len(sub_bytes) >= len(font_bytes):
            return font_bytes, False, 'not_smaller'
        sub_name = pymupdf.Font(fontbuffer=sub_bytes).name
        if font_identity_norm(sub_name) != font_identity_norm(target_name):
            return font_bytes, False, 'identity_mismatch'
        return sub_bytes, True, None
    except Exception as exc:
        return font_bytes, False, str(exc) or type(exc).__name__


def subset_font_bytes(font_bytes, text, expected_name=None):
    """Subset font bytes via optional fontTools while preserving verified internal font identity."""
    sub_bytes, did_subset, _ = subset_font_bytes_detailed(font_bytes, text, expected_name=expected_name)
    return sub_bytes, did_subset


def embedded_font_name(data):
    import pymupdf
    if data.startswith(b'wOF2'):
        from fontTools.ttLib.woff2 import decompress
        sfnt = io.BytesIO()
        decompress(io.BytesIO(data), sfnt)
        data = sfnt.getvalue()
    return pymupdf.Font(fontbuffer=data).name


def _is_locked_revision(root, folder, task_id, revision):
    for marker in (
        folder / 'html_binding.json',
        folder / 'pdf_binding.json',
        folder / '审查' / 'content-page.json',
        folder / '审查' / 'pdf.json',
    ):
        if s.is_file(marker):
            return True
    reg = s.path(root, f'交付/{task_id}/{revision}/登记.json')
    return s.is_file(reg)


def _scan_dir_resources(folders):
    total_files = 0
    total_bytes = 0
    unique_hashes = {}
    for res_dir in folders:
        if not s.is_dir(res_dir):
            continue
        for f in sorted(res_dir.rglob('*')):
            if not s.is_file(f):
                continue
            raw = s.read_bytes(f)
            total_files += 1
            total_bytes += len(raw)
            h = hashlib.sha256(raw).hexdigest()
            unique_hashes.setdefault(h, len(raw))
    unique_bytes = sum(unique_hashes.values())
    return {
        'files': total_files,
        'bytes': total_bytes,
        'unique_files': len(unique_hashes),
        'unique_bytes': unique_bytes,
        'duplicate_bytes': max(0, total_bytes - unique_bytes),
    }


def compact_workspace(root, *, dry_run=True):
    """Audit resource duplication across tasks/deliveries and safely deduplicate unlocked draft revisions into 资产池/."""
    root = Path(root).absolute()
    pool_dir = s.path(root, POOL_DIR)
    pool_files = 0
    pool_bytes = 0
    if s.is_dir(pool_dir):
        for f in sorted(pool_dir.rglob('*')):
            if s.is_file(f):
                pool_files += 1
                pool_bytes += s.stat_path(f).st_size

    task_res_dirs = []
    delivery_res_dirs = []
    task_html_count = 0
    task_html_bytes = 0
    delivery_html_count = 0
    delivery_html_bytes = 0
    migratable_items = []
    locked_revisions = 0

    task_root = s.path(root, '任务')
    if s.is_dir(task_root):
        for rev_dir in sorted(task_root.glob('*/版本/*')):
            if not s.is_dir(rev_dir):
                continue
            tid = rev_dir.parent.parent.name
            rev = rev_dir.name
            res_dir = rev_dir / '资源'
            if s.is_dir(res_dir):
                task_res_dirs.append(res_dir)
            html_file = rev_dir / 'resume.html'
            if s.is_file(html_file):
                task_html_count += 1
                task_html_bytes += s.stat_path(html_file).st_size

            content_file = rev_dir / 'content.json'
            if not s.is_file(content_file):
                continue
            content = s.read_json(content_file)
            resources = content.get('resources')
            if not isinstance(resources, dict) or not resources:
                continue
            has_local_res = any(isinstance(v, str) and not is_pool_path(v) for v in resources.values())
            if not has_local_res:
                continue
            if _is_locked_revision(root, rev_dir, tid, rev):
                locked_revisions += 1
            else:
                migratable_items.append((tid, rev, rev_dir, content))

    deliv_root = s.path(root, '交付')
    if s.is_dir(deliv_root):
        for deliv_dir in sorted(deliv_root.glob('*/*')):
            if not s.is_dir(deliv_dir):
                continue
            res_dir = deliv_dir / '资源'
            if s.is_dir(res_dir):
                delivery_res_dirs.append(res_dir)
            html_file = deliv_dir / 'resume.html'
            if s.is_file(html_file):
                delivery_html_count += 1
                delivery_html_bytes += s.stat_path(html_file).st_size

    task_resources = _scan_dir_resources(task_res_dirs)
    delivery_resources = _scan_dir_resources(delivery_res_dirs)

    migrated_revisions = 0
    reclaimed_bytes = 0
    if not dry_run and migratable_items:
        with s.lock(root):
            changes = {}
            planned_unlink = []
            for tid, rev, rev_dir, content in migratable_items:
                if _is_locked_revision(root, rev_dir, tid, rev):
                    continue
                new_res = dict(content.get('resources', {}))
                changed_rev = False
                for key, rel in list(new_res.items()):
                    if not isinstance(rel, str) or is_pool_path(rel):
                        continue
                    src = s.path(rev_dir, rel)
                    if not s.is_file(src):
                        continue
                    pool_rel, raw = stage_asset(root, src)
                    if raw is not None and pool_rel not in changes:
                        changes[pool_rel] = raw
                    new_res[key] = pool_rel
                    digest = Path(pool_rel).stem
                    planned_unlink.append((src, pool_rel, digest, rev_dir / '资源'))
                    changed_rev = True
                if changed_rev:
                    updated = dict(content)
                    updated['resources'] = new_res
                    c_rel = rev_dir.relative_to(root).as_posix() + '/content.json'
                    changes[c_rel] = s.json_bytes(updated)
                    migrated_revisions += 1
            if changes:
                s.commit(root, changes)
            res_dirs_to_prune = set()
            for src, pool_rel, digest, res_dir in planned_unlink:
                dest = s.path(root, pool_rel)
                if not s.is_file(dest):
                    continue
                if hashlib.sha256(s.read_bytes(dest)).hexdigest() != digest:
                    continue
                if s.is_file(src):
                    reclaimed_bytes += s.stat_path(src).st_size
                    os.unlink(s.io_path(src))
                    res_dirs_to_prune.add(res_dir)
            for res_dir in sorted(res_dirs_to_prune):
                try:
                    if s.is_dir(res_dir) and not any(res_dir.iterdir()):
                        res_dir.rmdir()
                except OSError:
                    pass
        if s.is_dir(pool_dir):
            pool_files = 0
            pool_bytes = 0
            for f in sorted(pool_dir.rglob('*')):
                if s.is_file(f):
                    pool_files += 1
                    pool_bytes += s.stat_path(f).st_size

    return {
        'dry_run': dry_run,
        'font_subset': font_subset_capability(),
        'pool': {'files': pool_files, 'bytes': pool_bytes},
        'task_resources': task_resources,
        'delivery_resources': delivery_resources,
        'html_files': {
            'task_count': task_html_count,
            'task_bytes': task_html_bytes,
            'delivery_count': delivery_html_count,
            'delivery_bytes': delivery_html_bytes,
        },
        'migratable_revisions': len(migratable_items),
        'locked_revisions': locked_revisions,
        'migrated_revisions': migrated_revisions,
        'reclaimed_bytes': reclaimed_bytes,
    }
