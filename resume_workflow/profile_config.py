"""Optional data-root profile configuration (Contract A: 配置/profile.json)."""
import copy
from pathlib import Path

from . import storage as s

PROFILE_REL = '配置/profile.json'

DEFAULT_PROFILE = {
    'schema_version': 1,
    'render': {
        'expected_fonts': {},
        'require_photo': False,
    },
    'webcopy': {
        'entry_mappings': {},
        'merged_entry_rules': [],
        'core_experience_prefixes': [],
        'summary_entry_ids': [],
    },
    'checklist': {
        'number_table_chapters': [],
        'number_table_title_keywords': ['荣誉', '奖项', '获奖'],
    },
    'legacy_exclude_prefixes': [],
}


def _validate_str_list(value, field_name):
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f'profile.json {field_name} must be a list of strings')
    return list(value)


def load_profile(root) -> dict:
    """Load optional data-root profile config, falling back to universal defaults when absent."""
    profile = copy.deepcopy(DEFAULT_PROFILE)
    if root is None:
        return profile
    try:
        root_path = Path(root).absolute()
        cfg_path = s.path(root_path, PROFILE_REL)
    except (TypeError, ValueError):
        return profile
    if not s.exists(cfg_path):
        return profile
    if not s.is_file(cfg_path):
        raise ValueError(f'profile.json must be a file: {cfg_path}')
    try:
        raw = s.read_json(cfg_path)
    except Exception as exc:
        raise ValueError(f'invalid profile.json: {exc}') from exc
    if not isinstance(raw, dict):
        raise ValueError('profile.json must contain a JSON object')

    if 'schema_version' in raw:
        sv = raw['schema_version']
        if isinstance(sv, bool) or sv != 1:
            raise ValueError(f'unsupported profile.json schema_version: {sv!r}')

    if 'render' in raw:
        render_cfg = raw['render']
        if not isinstance(render_cfg, dict):
            raise ValueError('profile.json render must be an object')
        if 'expected_fonts' in render_cfg:
            ef = render_cfg['expected_fonts']
            if not isinstance(ef, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in ef.items()
            ):
                raise ValueError('profile.json render.expected_fonts must map font keys to string names')
            profile['render']['expected_fonts'] = dict(ef)
        if 'require_photo' in render_cfg:
            rp = render_cfg['require_photo']
            if not isinstance(rp, bool):
                raise ValueError('profile.json render.require_photo must be a boolean')
            profile['render']['require_photo'] = rp
        for k, v in render_cfg.items():
            if k not in ('expected_fonts', 'require_photo'):
                profile['render'][k] = copy.deepcopy(v)

    if 'webcopy' in raw:
        wc_cfg = raw['webcopy']
        if not isinstance(wc_cfg, dict):
            raise ValueError('profile.json webcopy must be an object')
        if 'entry_mappings' in wc_cfg:
            em = wc_cfg['entry_mappings']
            if not isinstance(em, dict) or not all(
                isinstance(k, str) and isinstance(v, list) and all(isinstance(x, str) for x in v)
                for k, v in em.items()
            ):
                raise ValueError('profile.json webcopy.entry_mappings must map string IDs to lists of string IDs')
            profile['webcopy']['entry_mappings'] = {k: list(v) for k, v in em.items()}
        if 'merged_entry_rules' in wc_cfg:
            rules = wc_cfg['merged_entry_rules']
            if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
                raise ValueError('profile.json webcopy.merged_entry_rules must be a list of rule objects')
            profile['webcopy']['merged_entry_rules'] = copy.deepcopy(rules)
        if 'core_experience_prefixes' in wc_cfg:
            profile['webcopy']['core_experience_prefixes'] = _validate_str_list(
                wc_cfg['core_experience_prefixes'], 'webcopy.core_experience_prefixes'
            )
        if 'summary_entry_ids' in wc_cfg:
            profile['webcopy']['summary_entry_ids'] = _validate_str_list(
                wc_cfg['summary_entry_ids'], 'webcopy.summary_entry_ids'
            )
        for k, v in wc_cfg.items():
            if k not in ('entry_mappings', 'merged_entry_rules', 'core_experience_prefixes', 'summary_entry_ids'):
                profile['webcopy'][k] = copy.deepcopy(v)

    if 'checklist' in raw:
        cl_cfg = raw['checklist']
        if not isinstance(cl_cfg, dict):
            raise ValueError('profile.json checklist must be an object')
        if 'number_table_chapters' in cl_cfg:
            profile['checklist']['number_table_chapters'] = _validate_str_list(
                cl_cfg['number_table_chapters'], 'checklist.number_table_chapters'
            )
        if 'number_table_title_keywords' in cl_cfg:
            profile['checklist']['number_table_title_keywords'] = _validate_str_list(
                cl_cfg['number_table_title_keywords'], 'checklist.number_table_title_keywords'
            )
        for k, v in cl_cfg.items():
            if k not in ('number_table_chapters', 'number_table_title_keywords'):
                profile['checklist'][k] = copy.deepcopy(v)

    if 'legacy_exclude_prefixes' in raw:
        profile['legacy_exclude_prefixes'] = _validate_str_list(
            raw['legacy_exclude_prefixes'], 'legacy_exclude_prefixes'
        )

    for k, v in raw.items():
        if k not in ('schema_version', 'render', 'webcopy', 'checklist', 'legacy_exclude_prefixes'):
            profile[k] = copy.deepcopy(v)

    return profile
