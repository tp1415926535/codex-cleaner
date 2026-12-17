"""Recognize narrow, versioned formats without extracting or executing contents."""
import os
import re
import stat
import zipfile
import zlib
from pathlib import Path

from .desktop import unlinked

TOOL_ZIP = re.compile(r'tools/windows-uia/(?:flaui|uiautomation)-mcp-\d+\.\d+\.\d+\.zip')
UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
MARKER = re.compile(fr'computer-use-turn-ended/{UUID}/{UUID}')
INTERRUPT = re.compile(fr'cache/computer-use/interrupts/{UUID}/{UUID}')
ARG0 = re.compile(r'tmp/arg0-windows/codex-arg0[A-Za-z0-9]+')
BACKUP = re.compile(r'backups/skill-links/[^/]+\.zip')


def invalid_component(part):
    if not part or part in ('.', '..') or part.endswith(('.', ' ')): return True
    if any(c in part for c in '\\:\0'): return True
    return os.path.isreserved(part) if hasattr(os.path, 'isreserved') else Path(part).is_reserved()


def matches_installation(archive):
    """Stream-compare every member against its installed counterpart, bounding work."""
    root = archive.with_suffix('')
    try:
        if not unlinked(archive) or not unlinked(root) or not root.is_dir(): return False
        if archive.stat().st_size > 512 * 1024**2: return False
        with zipfile.ZipFile(archive) as package:
            seen = set()
            total = 0
            if len(package.filelist) > 4096: return False
            for item in package.infolist():
                parts = item.orig_filename.removesuffix('/').split('/')
                if (any(invalid_component(part) for part in parts) or item.flag_bits & 1
                        or stat.S_ISLNK(item.external_attr >> 16)
                        or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    return False
                target = root.joinpath(*parts)
                if not unlinked(target) or not target.resolve().is_relative_to(root.resolve()): return False
                if item.is_dir():
                    if item.file_size or not target.is_dir(): return False
                    continue
                total += item.file_size
                if target in seen or total > 1024**3: return False
                seen.add(target)
                before = target.stat()
                if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                        or before.st_size != item.file_size): return False
                with target.open('rb') as installed, package.open(item) as packed:
                    while chunk := packed.read(1024**2):
                        if installed.read(len(chunk)) != chunk: return False
                    if installed.read(1): return False
                after = target.stat()
                if before.st_ino != after.st_ino or before.st_mtime_ns != after.st_mtime_ns: return False
            return bool(seen)
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error):
        return False
