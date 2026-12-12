"""Persist model-authored screening, deterministic logic and scoped dependencies."""
from datetime import datetime, timezone
from time import perf_counter
from . import storage as s, evidence, jobs
from .qualification_logic import evaluate_logic, logic_refs

STAGES = ('qualification', 'matching', 'deep', 'research')
SCORE_KEYS = {'score', 'total_score', 'weighted_score', 'fit_score', '总分', '加权分'}
SPLIT_EVENT_THRESHOLD_BYTES = 2 * 1024 * 1024


def _no_scores(value):
    if isinstance(value, dict):
        if SCORE_KEYS.intersection(value):
            raise ValueError('cross-job/keyword scores are not a screening judgment')
        for child in value.values():
            _no_scores(child)
    elif isinstance(value, list):
        for child in value:
            _no_scores(child)


def _path(identity):
    return f'筛选/{jobs.business_id(identity)}/记录.json'


def _events_dir(identity):
    return f'筛选/{jobs.business_id(identity)}/事件'


def _load_base(root, identity):
    return s.read_json(s.path(root, _path(identity)))


def _load_split_events(root, identity):
    folder = s.path(root, _events_dir(identity))
    if not folder.is_dir():
        return []
    events = []
    for p in sorted(folder.glob('*.json')):
        batch = s.read_json(p)
        rows = batch.get('events') if isinstance(batch, dict) else batch
        if isinstance(rows, list):
            events.extend(rows)
    return events


def load(root, identity, *, base=None):
    if base is None:
        base = _load_base(root, identity)
    split_events = _load_split_events(root, identity)
    if not split_events:
        return base
    merged = []
    seen = set()
    for event in [*base.get('events', []), *split_events]:
        eid = event.get('id')
        if eid and eid in seen:
            continue
        if eid:
            seen.add(eid)
        merged.append(event)
    return {**base, 'events': merged}


def create(root, identity, ids):
    with s.lock(root):
        if len(ids) != len(set(ids)):
            raise ValueError('duplicate scoped job')
        for job_id in ids:
            jobs.open_job(root, job_id)
        if s.path(root, _path(identity)).exists():
            raise FileExistsError(identity)
        row = {'id': identity, 'jobs': ids, 'events': [], 'comparisons': [], 'selections': []}
        s.commit(root, {_path(identity): s.json_bytes(row)})
        return row


def _validate_jd_ref(root, job_id, job, jd_ref):
    if not isinstance(jd_ref, dict) or not str(jd_ref.get('quote') or '').strip():
        raise ValueError('requirement needs actual JD/source quote')
    kind = jd_ref.get('kind')
    if kind not in ('job', 'policy', 'source'):
        raise ValueError(f'jd_ref kind must be job/policy/source, got {kind!r}')
    if kind == 'job':
        if jd_ref.get('id') != job_id:
            raise ValueError(f'jd_ref job mismatch: clause cites {jd_ref.get("id")!r}, not target {job_id!r}')
    elif kind == 'policy':
        policy_id = jd_ref.get('id')
        if not policy_id:
            raise ValueError('policy jd_ref requires policy id')
        policy_path = s.path(root, f'岗位/共同条件/{jobs.business_id(policy_id)}.json')
        if not policy_path.exists():
            raise ValueError(f'policy {policy_id!r} does not exist')
        policy = s.read_json(policy_path)
        applicable_jobs = policy.get('content', {}).get('jobs', [])
        if job_id not in applicable_jobs:
            raise ValueError(f'policy {policy_id!r} is not applicable to job {job_id!r}')
    else:
        rel_path = str(jd_ref.get('path') or '').replace('\\', '/')
        if not rel_path:
            raise ValueError('source jd_ref requires path')
        job_jd = str(job.get('jd') or '').replace('\\', '/')
        job_prefixes = (
            f'{jobs.job_dir_rel(root, job_id)}/',
            f'岗位/{jobs.business_id(job_id)}/',
        )
        if jd_ref.get('scope') != 'job-specific' and rel_path != job_jd and not rel_path.startswith(job_prefixes):
            raise ValueError(
                'cross-job source cannot bypass job policy; register shared policy via `job policy` and cite kind=policy')


def _validate_fact_ref(root, job_id, fact_ref, jd_ref, required):
    if fact_ref is None:
        if required:
            raise ValueError('confirmed candidate judgment needs candidate fact_ref with quote')
        return
    if not isinstance(fact_ref, dict) or not str(fact_ref.get('quote') or '').strip():
        raise ValueError('confirmed candidate judgment needs a fact quote')
    kind = fact_ref.get('kind')
    if kind in ('job', 'policy'):
        raise ValueError(f'fact_ref cannot cite {kind!r} as candidate fact; personal fact evidence still missing')
    if kind == 'material':
        name = fact_ref.get('name')
        allowed_note = f'岗位/{job_id}/备注'
        if name not in ('背景', '兴趣', '偏好', allowed_note):
            raise ValueError(f'fact_ref material {name!r} is not candidate facts or target job notes')
    elif kind == 'source':
        if fact_ref.get('fact_basis') != 'candidate-proof':
            raise ValueError('source fact_ref requires fact_basis="candidate-proof"; job announcements cannot be cited as candidate facts')
        rel_path = str(fact_ref.get('path') or '').replace('\\', '/')
        if not rel_path or rel_path.startswith(('岗位/', '输入/采集池/')):
            raise ValueError(f'fact_ref source {rel_path!r} points to job/crawl area, not candidate proof')
        if jd_ref.get('kind') == 'source' and str(jd_ref.get('path') or '').replace('\\', '/') == rel_path:
            raise ValueError('fact_ref cannot cite the same job source document as jd_ref')
    else:
        raise ValueError(f'unsupported fact_ref kind {kind!r}; expected candidate material or candidate-proof source')


def _qualify(root, item):
    rows = item['requirements']
    if not rows:
        raise ValueError('declare sourced requirements, including explicit not-applicable clauses')
    job_id = item['job_id']
    job = jobs.open_job(root, job_id)
    by_id = {}
    refs = []
    for row in rows:
        key = row['requirement_id']
        if key in by_id or not row.get('reason'):
            raise ValueError('duplicate requirement or missing semantic reason')
        if row['requirement_type'] not in ('mandatory', 'priority', 'ambiguous'):
            raise ValueError('requirement type must distinguish mandatory/priority/ambiguous')
        if row['applicability'] not in ('applicable', 'not_applicable', 'unknown'):
            raise ValueError('unknown requirement applicability')
        if row['candidate_status'] not in ('confirmed_met', 'confirmed_not_met', 'unknown'):
            raise ValueError('candidate status is not a three-state judgment')
        if row.get('scope') == 'open_related' and row['candidate_status'] == 'confirmed_not_met':
            raise ValueError('open related fields cannot fail merely because not listed')
        jd_ref = row.get('jd_ref')
        _validate_jd_ref(root, job_id, job, jd_ref)
        refs.append(jd_ref)
        fact_ref = row.get('fact_ref')
        if row['candidate_status'] != 'unknown':
            _validate_fact_ref(root, job_id, fact_ref, jd_ref, required=True)
            refs.append(fact_ref)
        elif fact_ref is not None:
            _validate_fact_ref(root, job_id, fact_ref, jd_ref, required=False)
            refs.append(fact_ref)
        by_id[key] = row
    logic = item['logic']
    declared = logic_refs(logic)
    if not declared.issubset(by_id):
        raise ValueError('logic references missing requirement')
    coverage = item['coverage']
    if coverage not in ('complete', 'partial', 'decisive'):
        raise ValueError('qualification coverage: complete/partial/decisive')
    if coverage == 'complete' and declared != {key for key, row in by_id.items() if row['requirement_type'] != 'priority'}:
        raise ValueError('complete logic must cover all declared hard/ambiguous clauses')
    local = evaluate_logic(logic, by_id)
    gate = local
    jd_status = job['jd_status']
    if coverage == 'complete' or jd_status != '全文':
        # This is a program input, not an optional author citation: completeness
        # determines whether an otherwise complete set may establish the gate.
        refs.append({'kind': 'job', 'id': job_id, 'fields': ['jd_status']})
    if jd_status != '全文':
        if coverage == 'complete' and local == 'FAIL':
            raise ValueError(
                f'non-full JD ({jd_status}) cannot record FAIL via coverage="complete"; use coverage="decisive" for decisive hard failure')
        if coverage == 'decisive':
            gate = 'FAIL' if local == 'FAIL' else 'UNCERTAIN'
        else:
            gate = 'UNCERTAIN'
    elif coverage == 'partial':
        gate = 'UNCERTAIN'
    elif coverage == 'decisive' and gate != 'FAIL':
        gate = 'UNCERTAIN'
    return gate, refs, local


def _sync_case_index(root, identity, full_case=None):
    from . import index_db
    if not s.is_file(index_db.db_path(root)):
        return
    case = full_case if full_case is not None else load(root, identity)
    case_id = case.get('id') or jobs.business_id(identity)
    selected = {
        job_id
        for selection in case.get('selections', [])
        for job_id in selection.get('jobs', [])
    }
    latest = {(event['job_id'], event['stage']): event for event in case.get('events', [])}
    gates_rows = [
        {**event, 'event_id': event['id'], 'is_selected': event['job_id'] in selected}
        for event in latest.values()
    ]
    index_db.upsert_screening_case(root, case_id, gates_rows)


def record(root, identity, spec):
    _no_scores(spec)
    if spec['stage'] not in STAGES or not spec.get('actor'):
        raise ValueError('explicit stage and semantic author required')
    started = datetime.now(timezone.utc).isoformat()
    clock = perf_counter()
    with s.lock(root):
        case = _load_base(root, identity)
        cache = {}
        added = []
        for item in spec['items']:
            if item['job_id'] not in case['jobs']:
                raise ValueError('assessment outside declared scope')
            refs = list(item.get('dependencies', []))
            row = {**item, 'id': s.uid(), 'stage': spec['stage'], 'actor': spec['actor']}
            row['basis'] = item.get('basis', spec.get('basis', 'current'))
            if row['basis'] not in ('current', 'historical'):
                raise ValueError('assessment basis: current/historical')
            row['current_applicability'] = 'NOT_REASSESSED' if row['basis'] == 'historical' else 'authored against cited inputs'
            if spec['stage'] == 'qualification':
                row['gate'], qualification_refs, row['logic_result'] = _qualify(root, item)
                refs += qualification_refs
            elif spec['stage'] == 'matching':
                judgment = item.get('judgment')
                tier = judgment.get('tier') if isinstance(judgment, dict) else None
                if not isinstance(tier, str) or not tier.strip():
                    raise ValueError('matching judgment must be an object with a non-empty string tier')
            elif not item.get('judgment'):
                raise ValueError('model-authored judgment/reasons required')
            if not any(ref['kind'] == 'job' and ref['id'] == item['job_id'] for ref in refs):
                refs.append({'kind': 'job', 'id': item['job_id']})
            row['evidence'] = evidence.capture(root, refs, cache)
            added.append(row)
        elapsed = perf_counter() - clock
        timing = {'started': started, 'ended': datetime.now(timezone.utc).isoformat(),
                  'persistence_seconds': elapsed, 'meaning': 'program time only; model/wait/retry time not inferred',
                  'author_timing': spec.get('timing')}
        for row in added:
            row['timing'] = timing
        base_file = s.path(root, _path(identity))
        events_folder = s.path(root, _events_dir(identity))
        if s.stat_path(base_file).st_size >= SPLIT_EVENT_THRESHOLD_BYTES or events_folder.exists():
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            rel = f'{_events_dir(identity)}/{stamp}-{s.uid()[:8]}.json'
            payload = {
                'format': 'screening-event-batch/1',
                'case_id': identity,
                'events': added,
            }
            s.commit(root, {rel: s.json_bytes(payload)})
        else:
            case['events'].extend(added)
            s.commit(root, {_path(identity): s.json_bytes(case)})
        _sync_case_index(root, identity)
        return added


record_event = record


def compare(root, identity, spec):
    _no_scores(spec)
    if not spec.get('actor') or not spec.get('reason'):
        raise ValueError('comparison needs actual author/reason')
    with s.lock(root):
        base = _load_base(root, identity)
        full = load(root, identity)
        members = [job for group in spec['groups'].values() for job in group]
        if len(members) != len(set(members)) or not set(members).issubset(full['jobs']):
            raise ValueError('comparison groups must be disjoint and within scope')
        event_ids = {event['id'] for event in full['events']}
        if not set(spec.get('assessment_ids', [])).issubset(event_ids):
            raise ValueError('comparison assessment reference missing')
        refs = list(spec.get('dependencies', []))
        for quota in spec.get('quotas', []):
            if quota['limit'] != 'UNKNOWN' and (type(quota['limit']) is not int or quota['limit'] < 0):
                raise ValueError('quota limit must be a sourced integer or UNKNOWN')
            if not set(quota['jobs']).issubset(full['jobs']):
                raise ValueError('quota scope outside case')
            refs.append(quota['source'])
        row = {**spec, 'id': s.uid(), 'evidence': evidence.capture(root, refs), 'boundary': 'model comparison; not submission authority'}
        base['comparisons'].append(row)
        s.commit(root, {_path(identity): s.json_bytes(base)})
        _sync_case_index(root, identity)
        return row


def select(root, identity, ids, mode, comparison_id=None, metadata=None):
    if mode not in ('parallel', 'ordered'):
        raise ValueError('selection must preserve parallel/ordered meaning')
    with s.lock(root):
        case = _load_base(root, identity)
        if len(ids) != len(set(ids)) or not set(ids).issubset(case['jobs']):
            raise ValueError('selection outside case or duplicated')
        checks = []
        selection_refs = list((metadata or {}).get('dependencies', []))
        selection_refs += [{'kind': 'job', 'id': job_id, 'fields': ['availability', 'jd_status']} for job_id in ids]
        if comparison_id:
            comparison = next(c for c in case['comparisons'] if c['id'] == comparison_id)
            for quota in comparison.get('quotas', []):
                count = len(set(ids).intersection(quota['jobs']))
                limit = quota['limit']
                count_state = 'UNKNOWN' if limit == 'UNKNOWN' else 'WITHIN' if count <= limit else 'EXCEEDED'
                occupied = quota.get('occupied', 'UNKNOWN')
                applicability = quota.get('applicability', 'UNKNOWN')
                if occupied != 'UNKNOWN' and (type(occupied) is not int or occupied < 0):
                    raise ValueError('occupied must be a factual nonnegative count or UNKNOWN')
                available = 'UNKNOWN' if limit == 'UNKNOWN' or occupied == 'UNKNOWN' else max(0, limit - occupied)
                state = 'UNKNOWN' if available == 'UNKNOWN' or applicability != 'confirmed' else 'WITHIN' if count <= available else 'EXCEEDED'
                checks.append({'name': quota['name'], 'selected': count, 'limit': limit, 'count_status': count_state,
                               'occupied': occupied, 'applicability': applicability, 'available_quota': available, 'status': state})
        row = {'id': s.uid(), 'jobs': ids, 'mode': mode, 'comparison_id': comparison_id,
               'quota_checks': checks, 'submission_status': 'NOT_ASSESSED',
               'role': (metadata or {}).get('role', 'user-selection'),
               'decision_text': (metadata or {}).get('decision_text'),
               'evidence': evidence.capture(root, selection_refs)}
        case['selections'].append(row)
        s.commit(root, {_path(identity): s.json_bytes(case)})
        _sync_case_index(root, identity)
        return row


def evaluate_case_reviews(root, case, *, job_ids=None, cache=None):
    cache = {} if cache is None else cache
    events = case.get('events', [])
    latest = {}
    latest_events = {}
    for event in events:
        key = (event.get('job_id'), event.get('stage'))
        latest[key] = event['id']
        latest_events[key] = event
    active = set(latest.values())

    target_jobs = set(job_ids) if job_ids is not None else None
    if target_jobs is None:
        relevant_comparisons = list(case.get('comparisons', []))
        relevant_selections = list(case.get('selections', []))
        eval_events = events
    else:
        target_event_ids = {e['id'] for e in events if e.get('job_id') in target_jobs}
        relevant_selections = [
            sel for sel in case.get('selections', [])
            if target_jobs.intersection(sel.get('jobs') or ())
        ]
        sel_comp_ids = {sel.get('comparison_id') for sel in relevant_selections if sel.get('comparison_id')}
        sel_member_jobs = {j for sel in relevant_selections for j in (sel.get('jobs') or ())}
        relevant_comparisons = []
        needed_event_ids = set(target_event_ids)
        for (jid, _stage), event_id in latest.items():
            if jid in sel_member_jobs:
                needed_event_ids.add(event_id)
        for comp in case.get('comparisons', []):
            group_members = {j for members in (comp.get('groups') or {}).values() for j in members}
            comp_eids = set(comp.get('assessment_ids', []))
            if (target_jobs.intersection(group_members)
                    or target_event_ids.intersection(comp_eids)
                    or comp.get('id') in sel_comp_ids):
                relevant_comparisons.append(comp)
                needed_event_ids.update(comp_eids)
        eval_events = [e for e in events if e.get('job_id') in target_jobs or e['id'] in needed_event_ids]

    event_reasons = {}
    for event in eval_events:
        reasons = list(evidence.changes(root, event.get('evidence', []), cache))
        if event.get('stage') == 'qualification' and event.get('coverage') == 'complete':
            captured = any(
                entry.get('ref', {}).get('kind') == 'job'
                and entry.get('ref', {}).get('id') == event.get('job_id')
                and 'jd_status' in entry.get('ref', {}).get('fields', [])
                for entry in event.get('evidence', [])
            )
            if not captured:
                reasons.append({
                    'job': event.get('job_id'),
                    'reason': 'stored qualification lacks program JD-completeness evidence; targeted reassessment required',
                })
        event_reasons[event['id']] = reasons

    comparisons = []
    for row in relevant_comparisons:
        reasons = list(evidence.changes(root, row.get('evidence', []), cache))
        for event_id in row.get('assessment_ids', []):
            if event_reasons.get(event_id) or event_id not in active:
                reasons.append({'assessment': event_id, 'reason': 'changed or superseded assessment'})
        comparisons.append({**row, 'needs_review': reasons})
    by_comparison = {row['id']: row for row in comparisons}

    selections = []
    for row in relevant_selections:
        reasons = list(evidence.changes(root, row.get('evidence', []), cache))
        comp_id = row.get('comparison_id')
        if comp_id and comp_id in by_comparison:
            reasons = reasons + list(by_comparison[comp_id]['needs_review'])
        scoped_jobs = set(row.get('jobs', []))
        for (jid, _stage), event_id in latest.items():
            if jid in scoped_jobs and event_reasons.get(event_id):
                reasons = reasons + [{'assessment': event_id, 'reason': 'selected job evidence changed'}]
        selections.append({**row, 'needs_review': reasons})

    return {
        'latest': latest,
        'latest_events': latest_events,
        'active': active,
        'event_reasons': event_reasons,
        'comparisons': comparisons,
        'selections': selections,
    }


def status(root, identity):
    case = load(root, identity)
    evaluated = evaluate_case_reviews(root, case)
    active = evaluated['active']
    states = evaluated['event_reasons']
    comparisons = evaluated['comparisons']
    choices = evaluated['selections']
    assessed = {event['job_id'] for event in case['events']}
    historical_labels = {}
    for event in case['events']:
        judgment = event.get('judgment')
        label = judgment.get('tier') if isinstance(judgment, dict) else None
        if event['id'] in active and event['basis'] == 'historical' and isinstance(label, (str, int, float)) and label:
            historical_labels[label] = historical_labels.get(label, 0) + 1
    return {
        **case,
        'events': [
            {**row, 'needs_review': states[row['id']], 'current': row['id'] in active}
            for row in case['events']
        ],
        'comparisons': comparisons,
        'selections': choices,
        'historical_labels': historical_labels,
        'coverage': {
            'total': len(case['jobs']),
            'assessed': len(assessed),
            'unassessed': [j for j in case['jobs'] if j not in assessed],
        },
    }


def brief(root, identity, material_names=None):
    """Read current scoped inputs once; equal JD bodies share a document slot."""
    with s.lock(root):
        case = load(root, identity)
        documents = []
        doc_slots: dict[str, int] = {}
        targets = []
        for job_id in case['jobs']:
            row = jobs.open_job(root, job_id)
            if row['jd'] is None:
                targets.append({'id': job_id, 'document': None, 'metadata': row})
                continue
            text = s.path(root, row['jd']).read_text(encoding='utf-8-sig')
            slot = doc_slots.get(text)
            if slot is None:
                slot = len(documents)
                documents.append(text)
                doc_slots[text] = slot
            targets.append({'id': job_id, 'document': slot, 'metadata': row})
        from . import materials
        profile = [materials.accept_material(root, name) for name in (material_names or [])]
        return {'case': identity, 'targets': targets, 'documents': documents, 'materials': profile,
                'instruction': 'Author semantic judgments with quotes; preserve unknowns/alternatives; no unified score.'}
