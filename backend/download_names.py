"""Names shown to the browser, independent of temporary media paths."""
from __future__ import annotations

import re
from urllib.parse import quote

_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028-\u202e\u2066-\u2069]+')
_DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])(?:\.|$)', re.I)
_EXTENSION = re.compile(r'\.[a-zA-Z0-9]{1,8}')


def download_filename(title: str | None, extension: str, *, fallback: str = '未命名作品') -> str:
    """Keep the work's title and the actual media extension within filesystem limits."""
    extension = extension.lower() if _EXTENSION.fullmatch(extension) else ''
    stem = _UNSAFE.sub('_', title).strip(' .') if isinstance(title, str) else ''
    if extension and stem.lower().endswith(extension):
        stem = stem[:-len(extension)].rstrip(' .')
    if not stem.strip('_. '):
        stem = fallback
    # Leave space below the common 255-byte limit for browser duplicate numbering.
    if _DEVICE.match(stem):
        stem = '_' + stem
    stem = stem.encode('utf-8')[:240 - len(extension)].decode('utf-8', 'ignore').rstrip(' .')
    return stem + extension


def attachment_header(filename: str) -> str:
    """Send a UTF-8 name with a safe ASCII fallback for older download clients."""
    stem, dot, extension = filename.rpartition('.')
    plain = re.sub(r'[^a-zA-Z0-9._ -]+', '_', stem if dot else filename).strip(' _.') or 'download'
    plain = download_filename(plain, dot + extension)
    return f"""attachment; filename="{plain}"; filename*=UTF-8''{quote(filename, safe='')}"""
