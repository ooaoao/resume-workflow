"""Source-bound personal A4 rendering. Machine checks never assert prose quality."""
import hashlib
from base64 import b64decode
from collections import Counter
from html.parser import HTMLParser
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
import pymupdf
from . import storage as s, tasks, presentation as p, assets, profile_config

def digest(data):
    return hashlib.sha256(data).hexdigest()

def validate_font_names(names, purpose, *, expected_fonts=None):
    if purpose not in ('personal', 'synthetic'):
        raise ValueError('resource_purpose must be personal/synthetic')
    if purpose == 'personal' and expected_fonts:
        if not isinstance(expected_fonts, dict):
            raise ValueError('expected_fonts must be a dict')
        for key, expected in expected_fonts.items():
            if key not in names or p.font_identity_norm(names[key]) != p.font_identity_norm(expected):
                raise ValueError('font identity mismatch: ' + str(key))

def font_failures(dom, expected):
    return p.platform_font_failures(dom, expected)

def validate_passive(raw):
    parsed = p.PassiveMarkup()
    parsed.feed(raw)
    parsed.close()
    if parsed.section:
        raise ValueError('unclosed HTML style/script')
    for url in parsed.urls:
        if not re.fullmatch('data:(font/(ttf|otf|woff2)|image/(jpeg|png));base64,[A-Za-z0-9+/=]+', url):
            raise ValueError('HTML must embed local fonts/images; external resource forbidden')
    return parsed.style_urls

def _education(folder, work):
    rows = []
    for row in work.get('education', []):
        source = row.get('source', {})
        source_path = source.get('path')
        quote = source.get('quote')
        snapshots = {ref['source']: ref['snapshot'] for ref in work['sources']}
        if source_path not in snapshots or not quote:
            raise ValueError('education source path/quote required')
        text = s.path(folder, snapshots[source_path]).read_text(encoding='utf-8-sig')
        if quote not in text:
            raise ValueError('education quote absent from saved source: ' + source_path)
        for key in ('school_id', 'school', 'major', 'date', 'degree'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise ValueError('education field missing: ' + key)
        if len(row.get('notes', [])) > 3:
            raise ValueError('education notes: at most three factual notes')
        rows.append({**row, 'badge': row.get('badge', ''), 'notes': row.get('notes', [])})
    return rows

def _chrome(explicit=None):
    if explicit:
        if Path(explicit).is_file():
            return str(Path(explicit).absolute())
        raise FileNotFoundError('Chromium not found; supply --chrome')
    candidates = [
        *(shutil.which(cmd) for cmd in (
            'chrome', 'google-chrome', 'google-chrome-stable',
            'chromium', 'chromium-browser', 'msedge', 'microsoft-edge',
        )),
    ]
    program_dirs = [os.environ[key] for key in ('ProgramFiles', 'ProgramFiles(x86)') if os.environ.get(key)]
    candidates.extend(Path(directory) / browser for browser in (
        'Google/Chrome/Application/chrome.exe', 'Microsoft/Edge/Application/msedge.exe',
    ) for directory in program_dirs)
    local_app_data = os.environ.get('LOCALAPPDATA')
    if local_app_data:
        candidates.extend([
            str(Path(local_app_data) / 'Google/Chrome/Application/chrome.exe'),
            str(Path(local_app_data) / 'Microsoft/Edge/Application/msedge.exe'),
        ])
    candidates.extend([
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        '/Applications/Chromium.app/Contents/MacOS/Chromium',
        '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
        '/usr/bin/google-chrome',
        '/usr/bin/google-chrome-stable',
        '/usr/bin/chromium',
        '/usr/bin/chromium-browser',
        '/usr/bin/microsoft-edge',
        '/snap/bin/chromium',
    ])
    for value in candidates:
        if value and Path(value).is_file():
            return str(Path(value).absolute())
    raise FileNotFoundError('Chromium not found; supply --chrome')

def _backend(folder, stage, chrome=None):
    node = shutil.which('node')
    if not node:
        raise FileNotFoundError('Node.js required')
    result = subprocess.run([node, str(Path(__file__).parent / 'renderer/render.mjs'), str(folder / 'resume.html'), str(folder), _chrome(chrome), stage], capture_output=True, text=True, encoding='utf8', timeout=115)
    s.atomic(folder / (stage + '_stage.log'), (result.stdout + '\n' + result.stderr).encode('utf8'))
    if result.returncode:
        raise RuntimeError('renderer failed; see ' + str(folder / (stage + '_stage.log')))
    if stage == 'html':
        probe = folder / '.html-pagination.pdf'
        with pymupdf.open(probe) as document:
            pagination = {'pages': len(document), 'pageSizesPt': [list(page.rect) for page in document],
                          'source': 'Chromium Page.printToPDF with the PDF-stage options; measurement only'}
        dom = s.read_json(folder / 'html_dom.json')
        dom['printPagination'] = pagination
        s.atomic(folder / 'html_dom.json', s.json_bytes(dom))
        probe.unlink()

def _basis(folder, root=None, overrides=None):
    overrides = overrides or {}
    files = ['作品.json', 'resume.html', 'html_dom.json', 'html_preview.png', 'html_check.json']
    files += [str(f.relative_to(folder)).replace('\\', '/') for sub in ('依据', '资源') if (folder / sub).exists() for f in (folder / sub).rglob('*') if f.is_file()]
    files += [name for name in ('content.json', 'config.json') if (folder / name).exists()]
    result = {
        name: digest(overrides[name] if name in overrides else s.path(folder, name).read_bytes())
        for name in sorted(files)
    }
    content_file = folder / 'content.json'
    pool_paths = set()
    if root is not None and content_file.exists():
        content = s.read_json(content_file)
        for rel in content.get('resources', {}).values():
            if isinstance(rel, str) and assets.is_pool_path(rel):
                norm_rel = rel.replace('\\', '/')
                pool_paths.add(norm_rel)
    audit_file = s.path(folder, 'compaction_audit.json')
    if root is not None and s.is_file(audit_file):
        for rel in s.read_json(audit_file)['pooled_resources'].values():
            if not assets.is_pool_path(rel):
                raise ValueError('invalid archived asset reference: ' + str(rel))
            pool_paths.add(rel)
    for rel in pool_paths:
        result[rel] = digest(s.read_bytes(s.path(root, rel)))
    return {k: result[k] for k in sorted(result)}

def binding(root, task_id, revision=None, pdf=False, *, overrides=None):
    overrides = overrides or {}
    from .source_workspaces import resolve
    task_root, local_id, _ = resolve(root, task_id)
    folder, work = tasks.get_revision(root, task_id, revision)
    return folder_binding(task_root, folder, local_id, work['revision'], pdf=pdf, overrides=overrides)

def folder_binding(root, folder, task_id, revision, *, pdf=False, overrides=None):
    """Recalculate the same binding for a revision or its delivery copy."""
    overrides = overrides or {}
    result = {'task': task_id, 'revision': revision, 'files': _basis(folder, root, overrides=overrides)}
    if pdf:
        for name in ('resume.pdf', 'pdf_check.json', 'pdf_dom.json', 'pdf_preview.png'):
            raw = overrides[name] if name in overrides else s.read_bytes(s.path(folder, name))
            result['files'][name] = digest(raw)
    return result

def _is_a4(width, height):
    return abs(width - 595.28) <= 1 and abs(height - 841.89) <= 1


def _html_pagination_failures(pagination):
    if not isinstance(pagination, dict) or pagination.get('pages') != 1:
        return ['HTML print pagination must have one A4 page']
    sizes = pagination.get('pageSizesPt', [])
    if (not isinstance(sizes, list) or len(sizes) != 1
            or not isinstance(sizes[0], list) or len(sizes[0]) != 4
            or not all(isinstance(value, (int, float)) for value in sizes[0])):
        return ['HTML print page size evidence missing']
    x0, y0, x1, y1 = sizes[0]
    return [] if _is_a4(x1 - x0, y1 - y0) else ['HTML print page size is not A4']


def _image_loaded(image):
    width = image.get('naturalWidth')
    return image.get('complete') is True and isinstance(width, (float, int)) and width > 0


class _ImageSources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources = []

    def handle_starttag(self, tag, attrs):
        if tag == 'img':
            self.sources.append(dict(attrs).get('src') or '')


def _photo_failures(folder, dom):
    failure = ['HTML requires a fully loaded embedded photo at least 40 × 40 pixels']
    images = dom.get('images', [])
    if not any(_image_loaded(image) and image['naturalWidth'] >= 40 for image in images):
        return failure
    # Older Chromium evidence records only the width. Pair loaded DOM images
    # with their embedded sources in document order to verify both dimensions.
    parser = _ImageSources()
    parser.feed(s.read_text(s.path(folder, 'resume.html'), encoding='utf-8-sig'))
    parser.close()
    if len(parser.sources) != len(images):
        return failure
    for image, source in zip(images, parser.sources):
        if not _image_loaded(image) or image['naturalWidth'] < 40:
            continue
        match = re.fullmatch(r'data:image/(?:jpeg|png);base64,([A-Za-z0-9+/=]+)', source)
        if match is None:
            continue
        try:
            photo = pymupdf.Pixmap(b64decode(match[1], validate=True))
        except (ValueError, RuntimeError):
            continue
        if photo.width >= 40 and photo.height >= 40:
            return []
    return failure


def html_evidence_failures(folder, dom, *, require_photo):
    """Validate the signed DOM and HTML against current formal requirements."""
    failures = _html_pagination_failures(dom.get('printPagination'))
    if require_photo:
        failures.extend(_photo_failures(folder, dom))
    return failures


def _check_dom(folder, dom, expected):
    failures = font_failures(dom, expected)
    if dom['overflow'] or dom['clipping']:
        failures.append('A4 content overflow/clipping')
    if dom['bodyHeight'] > dom['page']['printArea']['height'] + 1:
        failures.append('A4 content exceeds one print area')
    if 'printPagination' in dom:
        failures.extend(_html_pagination_failures(dom['printPagination']))
    if any(not _image_loaded(image) for image in dom['images']):
        failures.append('image incomplete')
    return {'failures': failures, 'font_names': expected, 'scope': 'technical print area only; content and actual page await independent review'}

def render_html(root, task_id, revision=None, chrome=None):
    from .source_workspaces import require_current
    from . import recovery
    require_current(task_id)
    with s.lock(root):
        recovery.assert_ready(root)
        folder, work = tasks.get_revision(root, task_id, revision)
        render_profile = profile_config.load_profile(root)['render']
        require_photo = render_profile['require_photo']
        if (folder / 'html_binding.json').exists():
            saved = s.read_json(folder / 'html_binding.json')
            if binding(root, task_id, work['revision']) != saved:
                raise ValueError('rendered work changed; save/import a new revision')
            check = s.read_json(folder / 'html_check.json')
            if not check['failures']:
                dom = s.read_json(folder / 'html_dom.json')
                failures = html_evidence_failures(folder, dom, require_photo=require_photo)
                if failures:
                    raise ValueError('new revision required for HTML technical checks: ' + ', '.join(failures))
            return {'path': str(folder), 'binding': saved, 'check': check}
        expected_fonts = render_profile['expected_fonts']
        if work['kind'] == 'structured':
            content = s.read_json(folder / 'content.json')
            config = s.read_json(folder / 'config.json')
            if content.get('education_record_ids') and (not work.get('education')):
                raise ValueError('explicit education rows bound to accepted source required')
            resources = content.get('resources', {})
            if not isinstance(resources, dict) or not {'font_w04', 'font_w05'} <= set(resources) or not set(resources) <= {'font_w04', 'font_w05', 'photo'}:
                raise ValueError('explicit font_w04/font_w05/photo required')
            has_photo = bool(isinstance(resources.get('photo'), str) and resources['photo'].strip())
            if require_photo and not has_photo:
                raise ValueError('explicit font_w04/font_w05/photo required')
            resolved_resources = {}
            for key in ('font_w04', 'font_w05'):
                rel = resources.get(key)
                if not isinstance(rel, str) or not rel.strip():
                    raise ValueError('explicit font_w04/font_w05/photo required')
                resolved_resources[key] = str(assets.resolve_asset(root, folder, rel))
            if has_photo:
                resolved_resources['photo'] = str(assets.resolve_asset(root, folder, resources['photo']))
            content['resources'] = resolved_resources
            raw, _, _, _, gen_resources = p.generated_document(
                content, config, root,
                preview=True, education=_education(folder, work),
                subset_fonts=True, require_photo=require_photo,
            )
            names = {key: gen_resources[key]['font_name'] for key in ('font_w04', 'font_w05')}
            validate_font_names(names, content.get('resource_purpose', 'personal'), expected_fonts=expected_fonts)
            s.atomic(folder / 'resume.html', raw.encode('utf8'))
            expected = {400: names['font_w04'], 500: names['font_w05']}
        else:
            raw = (folder / 'resume.html').read_text(encoding='utf-8-sig')
            style_urls = validate_passive(raw)
            fonts = [url.split(',', 1)[1] for url in style_urls if url.startswith('data:font/')]
            if len(fonts) != 2:
                raise ValueError('imported HTML needs two embedded fonts for actual identity checks')
            names = dict(zip(('font_w04', 'font_w05'), [assets.embedded_font_name(b64decode(b)) for b in fonts]))
            validate_font_names(
                names, 'personal' if work['purpose'] == 'resume' else 'synthetic',
                expected_fonts=expected_fonts,
            )
            expected = {400: names['font_w04'], 500: names['font_w05']}
        _backend(folder, 'html', chrome)
        dom = s.read_json(folder / 'html_dom.json')
        check = _check_dom(folder, dom, expected)
        if require_photo:
            check['failures'].extend(_photo_failures(folder, dom))
        check_bytes = s.json_bytes(check)
        bound = binding(root, task_id, work['revision'], overrides={'html_check.json': check_bytes})
        rev_rel = tasks.revision_path(task_id, work['revision'])
        s.commit(root, {
            f'{rev_rel}/html_check.json': check_bytes,
            f'{rev_rel}/html_binding.json': s.json_bytes(bound),
        })
        return {'path': str(folder), 'binding': bound, 'check': check}

def render_pdf(root, task_id, revision=None, chrome=None, formal=False):
    from .source_workspaces import require_current
    require_current(task_id)
    from . import delivery, recovery
    with s.lock(root):
        recovery.assert_ready(root)
        if formal and tasks.load(root, task_id)['job_id'] is None:
            raise ValueError('formal resume PDF requires actual job/JD')
        folder, work = tasks.get_revision(root, task_id, revision)
        if formal and work.get('purpose') == 'intermediate':
            raise ValueError('intermediate artifact cannot be rendered as a formal PDF')
        current = binding(root, task_id, work['revision'])
        if s.read_json(folder / 'html_binding.json') != current:
            raise ValueError('HTML/source changed after page rendering')
        check = s.read_json(folder / 'html_check.json')
        if check['failures']:
            raise ValueError('HTML technical checks failed: ' + '; '.join(check['failures']))
        if formal:
            delivery.require_review(root, task_id, work['revision'], 'content-page', current)
        if (folder / 'pdf_binding.json').exists():
            saved = s.read_json(folder / 'pdf_binding.json')
            if saved != binding(root, task_id, work['revision'], pdf=True):
                raise ValueError('PDF changed; new revision required')
            return {
                'path': str(folder),
                'binding': saved,
                'check': s.read_json(folder / 'pdf_check.json'),
                'purpose': 'formal-candidate' if formal else 'intermediate; not delivered',
            }
        before = s.read_json(folder / 'html_dom.json')
        if 'visibleText' not in before:
            raise ValueError('HTML lacks visible layout text evidence; save/import a new revision and render HTML before PDF')
        _backend(folder, 'pdf', chrome)
        dom = s.read_json(folder / 'pdf_dom.json')
        expected = {int(k): v for k, v in check['font_names'].items()}
        result = _check_dom(folder, dom, expected)
        if dom['text'] != before['text'] or dom['nodes'] != before['nodes'] or dom['visibleText'] != before['visibleText']:
            result['failures'].append('PDF-stage DOM differs from reviewed HTML stage')
        with pymupdf.open(folder / 'resume.pdf') as doc:
            result['pages'] = len(doc)
            if len(doc) != 1:
                result['failures'].append('PDF must have one A4 page')
            # Geometric sorting can reorder inline text with differing glyph
            # metrics. Preserve PDF stream order for contiguous-node checks.
            text = ''.join((page.get_text(sort=False) for page in doc))
            norm = lambda value: re.sub('\\s+', '', value)
            pdf_text = norm(text)
            if Counter(norm(dom['visibleText'])) != Counter(pdf_text):
                result['failures'].append('PDF complete visible text differs (including mixed emphasis text)')
            for node in dom['nodes']:
                if norm(node['text']) not in pdf_text:
                    result['failures'].append('PDF missing visible text: ' + node['text'][:100])
            entries = []
            for page in doc:
                if not _is_a4(page.rect.width, page.rect.height):
                    result['failures'].append('PDF page size is not A4')
                for font in page.get_fonts(full=True):
                    name, extension, kind, data = doc.extract_font(font[0])
                    entries.append({'name': name, 'bytes': len(data), 'buf': data})
            result['failures'] += p.pdf_font_identity_failures(entries, expected)
            doc[0].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5)).save(folder / 'pdf_preview.png')
        check_bytes = s.json_bytes(result)
        bound = binding(root, task_id, work['revision'], pdf=True, overrides={'pdf_check.json': check_bytes})
        rev_rel = tasks.revision_path(task_id, work['revision'])
        s.commit(root, {
            f'{rev_rel}/pdf_text.txt': text.encode('utf8'),
            f'{rev_rel}/pdf_check.json': check_bytes,
            f'{rev_rel}/pdf_binding.json': s.json_bytes(bound),
        })
        return {'path': str(folder), 'binding': bound, 'check': result,
                'purpose': 'formal-candidate' if formal else 'intermediate; not delivered',
                **tasks.sync_task_index(root, tasks.load(root, task_id))}
