"""Independent resume workflow. No legacy runtime dependency."""
import json
import subprocess
from pathlib import Path

__version__ = '0.4.0'


def version_info():
    pkg_dir = Path(__file__).resolve().parent
    repo_dir = pkg_dir.parent
    commit = None
    try:
        res = subprocess.run(
            ['git', '-C', str(repo_dir), 'rev-parse', '--short', 'HEAD'],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0 and res.stdout.strip():
            commit = res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        commit = None

    release_meta = repo_dir / '.release-meta.json'
    release = None
    if release_meta.is_file():
        try:
            release = json.loads(release_meta.read_text(encoding='utf-8-sig'))
            if commit is None:
                commit = release.get('source_commit')
        except (OSError, ValueError):
            release = None

    return {
        'version': __version__,
        'package_path': str(pkg_dir),
        'commit': commit,
        'release': release,
    }
