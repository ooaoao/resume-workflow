"""Task/user fact supplements and retryable writes through the material boundary."""
from . import storage as s, materials, evidence
from .jobs import business_id


def _path(identity):
    return f'资料补充/{business_id(identity)}.json'


def _validate_proposed_text(text):
    if not isinstance(text, str) or not text.strip():
        raise ValueError('supplement requires non-empty proposed_text')
    materials.validate_text(text, '<supplement>')


def add(root, identity, spec):
    for key in ('statement', 'confirmed_by', 'confirmation'):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            raise ValueError('supplement requires actual statement/confirmation: ' + key)
    _validate_proposed_text(spec.get('proposed_text'))
    materials.rel(spec['material'])
    with s.lock(root):
        p = s.path(root, _path(identity))
        if p.exists():
            raise FileExistsError(identity)
        materials.version(root, spec['material'], spec['base_revision'])
        if spec.get('task_id'):
            from .tasks import load
            load(root, spec['task_id'])
        row = {**spec, 'id': identity, 'state': 'pending', 'history': [],
               'evidence': evidence.capture(root, spec.get('dependencies', []))}
        s.commit(root, {_path(identity): s.json_bytes(row)})
        return row


def show(root, identity):
    return s.read_json(s.path(root, _path(identity)))


def revise(root, identity, base_revision, proposed_text):
    _validate_proposed_text(proposed_text)
    with s.lock(root):
        row = show(root, identity)
        if row['state'] == 'saved':
            raise ValueError('saved supplement is immutable; create another supplement')
        materials.version(root, row['material'], base_revision)
        row['history'].append({'base_revision': row['base_revision'], 'proposed_text': row.get('proposed_text')})
        row.update(base_revision=base_revision, proposed_text=proposed_text, state='pending')
        s.commit(root, {_path(identity): s.json_bytes(row)})
        return row


def apply(root, identity):
    with s.lock(root):
        row = show(root, identity)
        if row['state'] == 'saved':
            return row['result']
        changes = evidence.changes(root, row.get('evidence', []))
        if changes:
            return {'status': 'conflict', 'reason': 'evidence_changed', 'needs_review': changes}

        def receipt(result):
            row.update(state='saved', result=result)
            return {_path(identity): s.json_bytes(row)}
        result = materials.write_material_locked(root, row['material'], row['base_revision'], row['proposed_text'], receipt)
        if result['status'] == 'conflict':
            row.update(state='conflict', result=result)
            s.commit(root, {_path(identity): s.json_bytes(row)})
        return result
