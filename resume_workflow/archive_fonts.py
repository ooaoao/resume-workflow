"""仅替换 style 元素中 @font-face 的内嵌字体，按原文偏移保留其余字节。"""
import base64
import io
import re
from html import unescape
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote

from .assets import collect_subset_chars


_QUOTED = r""""[^"\\]*(?:\\.[^"\\]*)*"|'[^'\\]*(?:\\.[^'\\]*)*'"""
_CSS_TOKEN = re.compile(
    rf'(?P<trivia>\s+|/\*.*?(?:\*/|\Z))|{_QUOTED}|'
    rf'(?P<url>url\(\s*(?:{_QUOTED}|[^)"\']*)\s*\))|'
    r'\\.|@?[\w-]+|.', re.I | re.S)
_FONT_DATA = re.compile(
    r'data:(?:font/(?:ttf|otf|sfnt)|application/(?:x-font-(?:ttf|otf|truetype|opentype)|'
    r'font-sfnt|octet-stream));base64,(.*)', re.I | re.S)
_FORMAT = re.compile(r"""\s*format\(\s*(['"]?)(truetype|opentype)\1\s*\)""", re.I)
_CSS_ESCAPE = re.compile(r'\\([0-9a-fA-F]{1,6})(?:\r\n|\s)?')
_ESCAPED_CHARACTER = re.compile(r'\\(?:([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|\r\n|[\r\n\f]|(.))')


def _decoded_reference(value):
    def decode_escape(match):
        if match[1]:
            code = int(match[1], 16)
            return chr(code) if 0 < code <= 0x10ffff else '\ufffd'
        return match[2] or ''

    return unquote(_ESCAPED_CHARACTER.sub(decode_escape, value)).casefold()


class _Page(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.lines = [0, *(m.end() for m in re.finditer('\n', source))]
        self.chars = set()
        self.styles = []
        self.image_urls = []
        self.other_urls = []
        self.has_base = False
        self.in_style = False
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.in_style = tag == 'style'
        if tag == 'base':
            self.has_base = True
        src = None
        if tag == 'img':
            # 只记录能在原始标签中无歧义定位的 src；其他写法保留本地副本。
            src = re.match(r'''<img\s+src\s*=\s*(["'])([^"']*)\1''',
                           self.get_starttag_text(), re.I)
            if src:
                line, column = self.getpos()
                self.image_urls.append((self.lines[line - 1] + column + src.start(2), src[2]))
        for name, value in attrs:
            if value and not value.lower().startswith('data:'):
                self.chars.update(value)
                self.css_chars(value)
                if name in ('src', 'srcset', 'href', 'poster') and not (name == 'src' and src):
                    self.other_urls.append(value)
                if name == 'style':
                    self.other_urls.extend(url for _, url in _css_urls(value))

    def handle_endtag(self, tag):
        if tag == 'style':
            self.in_style = False

    def css_chars(self, value):
        for escape in _CSS_ESCAPE.finditer(value):
            point = int(escape[1], 16)
            if 0 < point <= 0x10ffff:
                self.chars.add(chr(point))

    def handle_data(self, value):
        self.chars.update(value)
        if self.in_style:
            line, column = self.getpos()
            self.styles.append((self.lines[line - 1] + column, value))
            self.css_chars(value)

    def literal_urls(self):
        yield from self.image_urls
        for offset, css in self.styles:
            for start, url in _css_urls(css):
                yield offset + start, url


def _css_urls(css):
    for token in _CSS_TOKEN.finditer(css):
        if token.lastgroup == 'url':
            argument = token[0][4:-1].strip()
            url = argument[1:-1] if argument.startswith(('"', "'")) else argument
            if url and not url.lower().startswith('data:'):
                yield token.start() + token[0].index(url, 4), url


def rewrite_local_urls(raw, targets):
    """只改写能定位到原文的 URL。其余引用（含转义）继续使用本地资源。"""
    source = raw.decode('utf-8')
    page = _Page(source)
    if page.has_base or any('@import' in css.lower() for _, css in page.styles):
        return raw, set(targets)
    edits = []
    unresolved = list(page.other_urls)
    for start, url in page.literal_urls():
        rel = url.removeprefix('./')
        if rel in targets and not any(char in url for char in '\\&%?#'):
            edits.append((start, start + len(url), rel))
        else:
            unresolved.append(url)
    names = {rel: PurePosixPath(rel).name.casefold() for rel in targets}
    for url in unresolved:
        if url.lower().startswith(('data:', 'https:', 'http:', '#', '//')):
            continue
        decoded = _decoded_reference(unescape(url))
        if not any(name in decoded for name in names.values()):
            # 无法判断这个本地 URL 指向哪个副本，不删除本页的任何候选资源。
            return raw, set(targets)
    edits.sort()
    # 屏蔽所有可精确替换的位置，再找仍依赖原文件的引用。
    parts = []
    end = 0
    for start, stop, _ in edits:
        parts.append(source[end:start])
        end = stop
    remainder = unescape(' '.join([*parts, source[end:]]))
    remaining = _decoded_reference(remainder)
    literal = unquote(remainder).casefold()
    kept = {rel for rel, name in names.items() if name in remaining or name in literal}
    parts = []
    end = 0
    for start, stop, rel in edits:
        if rel not in kept:
            ext = PurePosixPath(rel).suffix.lower()[1:]
            mime = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png'}.get(ext, 'font/' + ext)
            encoded = base64.b64encode(targets[rel]).decode('ascii')
            parts.extend((source[end:start], f'data:{mime};base64,{encoded}'))
            end = stop
    parts.append(source[end:])
    return ''.join(parts).encode('utf-8'), kept


def _woff2(encoded, chars):
    try:
        from fontTools import subset
        from fontTools.ttLib import TTFont

        raw = base64.b64decode(''.join(encoded.split()), validate=True)
        if raw[:4] not in (b'OTTO', b'\x00\x01\x00\x00', b'true'):
            raise ValueError('字体不是完整的 TTF/OTF')
        options = subset.Options(layout_features=['*'], name_IDs=['*'], name_languages=['*'],
                                 name_legacy=True, notdef_outline=True)
        with TTFont(io.BytesIO(raw), recalcTimestamp=False) as font:
            cutter = subset.Subsetter(options=options)
            cutter.populate(text=chars)
            cutter.subset(font)
            font.flavor = 'woff2'
            output = io.BytesIO()
            font.save(output)
        data = output.getvalue()
        if len(data) >= len(raw):
            raise ValueError('子集字体未变小')
        return 'data:font/woff2;base64,' + base64.b64encode(data).decode('ascii')
    except Exception as exc:
        raise ValueError(f'字体子集化失败：{exc}') from exc


def _font_sources(css):
    depth = 0
    brackets = 0
    rule_head = True
    face_prelude = face = False
    descriptor = ''
    for token in _CSS_TOKEN.finditer(css):
        if token.lastgroup == 'trivia':
            continue
        value = token[0].lower()
        if value in ('(', '['):
            if depth == 0:
                face_prelude = rule_head = False
            brackets += 1
        elif value in (')', ']'):
            brackets = max(0, brackets - 1)
        elif brackets:
            continue
        elif value == '{':
            if depth == 0:
                face = face_prelude
            depth += 1
            descriptor = 'start'
        elif value == '}':
            depth = max(0, depth - 1)
            if depth == 0:
                face = face_prelude = False
                rule_head = True
        elif depth == 0:
            face_prelude = rule_head and value == '@font-face'
            rule_head = value == ';'
        elif face and depth == 1:
            if value == ';':
                descriptor = 'start'
            elif descriptor == 'start':
                descriptor = 'colon' if value == 'src' else ''
            elif descriptor == 'colon':
                descriptor = 'src' if value == ':' else ''
            elif descriptor == 'src' and token.lastgroup == 'url':
                yield token


def compact_html(raw):
    source = raw.decode('utf-8')  # 保留 BOM、CRLF 和属性引号。
    page = _Page(source)
    chars = collect_subset_chars(''.join(ch + ch.upper() + ch.lower() for ch in page.chars))
    edits = []
    for offset, css in page.styles:
        for token in _font_sources(css):
            url = token[0][4:-1].strip().strip('"\'')
            match = _FONT_DATA.fullmatch(url)
            if match:
                start = token.start() + token[0].index(url)
                edits.append((offset + start, offset + start + len(url), _woff2(match[1], chars)))
                fmt = _FORMAT.match(css, token.end())
                if fmt:
                    edits.append((offset + fmt.start(2), offset + fmt.end(2), 'woff2'))
            elif not url.lower().startswith('data:font/woff'):
                raise ValueError('字体来源缺失或不受支持')
    if not edits:
        return None
    parts = []
    cursor = 0
    for start, end, value in edits:
        parts.extend((source[cursor:start], value))
        cursor = end
    parts.append(source[cursor:])
    return ''.join(parts).encode('utf-8')
