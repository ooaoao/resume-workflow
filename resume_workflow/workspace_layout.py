"""Business domains and rebuildable files in a workspace data root."""
import os
from pathlib import PurePosixPath

from . import storage as s


CORE_DOMAINS = (
    '主资料', '历史', '索引', '来源', '岗位', '任务', '筛选', '业务记录',
    '资料补充', '交付', '迁入', '参照', '来源保存', '资产池', '网申资料', '网申材料', '配置',
)
DERIVED_INDEX_FILES = ('索引/workspace.db', '索引/workspace.db-wal', '索引/workspace.db-shm')
_DERIVED_INDEX_ALL = DERIVED_INDEX_FILES + ('索引/workspace.db-journal',)
_DERIVED_INDEX_LOWER = frozenset(p.lower() for p in _DERIVED_INDEX_ALL)
CONFLICT_PROTECTED_FILES = (
    '网申资料/背景素材库_网申直填专用版.md', '网申资料/.webcopy-sync.json', '配置/profile.json',
)


def is_derived_index_path(rel_posix: str) -> bool:
    relative = PurePosixPath(str(rel_posix).replace('\\', '/')).as_posix()
    if os.name == 'nt':
        return relative.lower() in _DERIVED_INDEX_LOWER
    return relative in _DERIVED_INDEX_ALL


def iter_domain_files(root, domains=CORE_DOMAINS, exclude_derived=True) -> list[str]:
    """List validated workspace files without following linked directories."""
    root = s.path(root, '')
    files = set()
    for domain in domains:
        domain_path = s.path(root, domain)
        if not s.is_dir(domain_path):
            continue
        pending = [domain_path]
        while pending:
            directory = pending.pop()
            with s.scandir(directory) as entries:
                for entry in entries:
                    relative = (directory / entry.name).relative_to(root).as_posix()
                    if exclude_derived and is_derived_index_path(relative):
                        continue
                    member = s.path(root, relative)
                    if s.is_dir(member):
                        pending.append(member)
                    elif s.is_file(member):
                        files.add(relative)
    return sorted(files)
