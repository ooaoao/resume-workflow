import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from resume_workflow import recovery, storage as s
from resume_workflow.workspace_layout import DERIVED_INDEX_FILES


class StorageAndRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.base / 'workspace'

    def test_long_path_transaction_resume_and_recovery(self):
        self.addCleanup(s.rmtree, self.base)
        parent = self.base.joinpath(*(['parent-' + 'p' * 70] * 4))
        root = parent / 'workspace'
        relative = ('目录-' + 'd' * 70 + '/') * 3 + '记录.txt'
        self.assertGreater(len(str(root / relative)), 260)
        self.assertGreater(len(str(root / '.pending')), 260)

        with s.lock(root):
            s.commit(root, {relative: b'original'})
            self.assertEqual(s.read_bytes(root / relative), b'original')
            s.prepare(root, {relative: b'recovered'}, {relative: b'original'})
        self.assertEqual(len(s.resume(root)['recovered']), 1)
        self.assertEqual(s.read_bytes(root / relative), b'recovered')

        empty = root / 'empty'
        s.mkdir(empty)
        snapshot = parent / 'snapshot'
        recovery.backup(root, snapshot)
        restored = parent / 'restored'
        s.mkdir(restored)
        recovery.restore(snapshot, restored)
        self.assertEqual(s.read_bytes(restored / relative), b'recovered')
        self.assertTrue(s.is_dir(restored / 'empty'))

        checkpoint = parent / 'checkpoint'
        recovery.checkpoint(root, checkpoint)
        restored_checkpoint = parent / 'restored-checkpoint'
        result = recovery.restore_checkpoint(checkpoint, restored_checkpoint)
        self.assertEqual(result['restored_files'], 1)
        self.assertEqual(s.read_bytes(restored_checkpoint / relative), b'recovered')

        other = str(Path(relative).with_name('other.txt'))
        with s.lock(root):
            s.commit(root, {other: b'original'})
            s.prepare(root, {relative: b'proposal', other: b'proposal'})
            s.atomic(root / relative, b'proposal')
            s.atomic(root / other, b'external edit')
        with self.assertRaises(s.Conflict):
            s.resume(root)
        conflict, = s.conflicts(root)
        self.assertEqual(conflict['state'], 'partial-conflict')
        s.resolve_conflict(root, conflict['id'], 'keep-current')
        self.assertEqual(s.conflicts(root), [])
        self.assertEqual(s.read_bytes(root / other), b'external edit')

    def hold_lock(self, executor, seconds):
        acquired = threading.Event()
        begin = threading.Event()

        def hold():
            with s.lock(self.root):
                acquired.set()
                if begin.wait(5):
                    threading.Event().wait(seconds)

        holder = executor.submit(hold)
        self.assertTrue(acquired.wait(5))
        return holder, begin

    def test_lock_retries_until_released(self):
        with ThreadPoolExecutor() as executor:
            holder, begin = self.hold_lock(executor, 0.15)
            start = time.monotonic()
            begin.set()
            with s.lock(self.root, timeout=2.0):
                self.assertGreaterEqual(time.monotonic() - start, 0.13)
            holder.result()

    def test_lock_timeout_and_immediate_attempts(self):
        def contend():
            with s.lock(self.root, timeout=0.05):
                self.fail('unexpected lock acquisition')

        with ThreadPoolExecutor() as executor:
            holder, begin = self.hold_lock(executor, 0.5)
            begin.set()
            with self.assertRaisesRegex(s.WorkspaceBusyError, r'lock timeout after 0\.05s'):
                executor.submit(contend).result()
            with patch('time.sleep') as sleep:
                for timeout in (0, -1):
                    with self.subTest(timeout=timeout), self.assertRaises(s.WorkspaceBusyError):
                        with s.lock(self.root, timeout=timeout):
                            self.fail('unexpected lock acquisition')
                sleep.assert_not_called()
            holder.result()
        with s.lock(self.root, timeout=0):
            pass

    def test_prepare_preserves_exception_when_retirement_fails(self):
        for failing_name in ('0.bin', 'result.json'):
            with self.subTest(failing_name=failing_name), s.lock(self.root):
                original = OSError('staging write failed')
                secondary = OSError('retirement write failed')
                atomic = s.atomic

                def fail_writes(path, data):
                    if path.name == '0.after':
                        raise original
                    if path.name == failing_name:
                        raise secondary
                    atomic(path, data)

                with patch.object(s, 'atomic', side_effect=fail_writes):
                    with self.assertRaises(OSError) as caught:
                        s.prepare(self.root, {'record.txt': b'new'})
                self.assertIs(caught.exception, original)
                self.assertIn(str(secondary), '\n'.join(original.__notes__))
                self.assertFalse(s.exists(self.root / 'record.txt'))

    def test_commit_chunked_entry_limit_and_empty_input(self):
        changes = {f'records/{index}.txt': str(index).encode() for index in range(250)}
        with s.lock(self.root), patch.object(s, 'commit', wraps=s.commit) as commit:
            result = s.commit_chunked(self.root, changes, chunk_size=100)
            self.assertEqual(result, {'chunks': 3, 'files': 250, 'bytes': sum(map(len, changes.values()))})
            self.assertEqual([len(call.args[1]) for call in commit.call_args_list], [100, 100, 50])
            commit.reset_mock()
            self.assertEqual(s.commit_chunked(self.root, {}), {'chunks': 0, 'files': 0, 'bytes': 0})
            commit.assert_not_called()
        for relative, content in changes.items():
            self.assertEqual(s.read_bytes(self.root / relative), content)

    def test_commit_chunked_byte_limit_and_oversized_file(self):
        changes = {'a': b'ab', 'b': b'cde', 'large': b'123456', 'empty': b'', 'c': b'abc'}
        expected = {relative: None for relative in changes}
        with s.lock(self.root), patch.object(s, 'commit', wraps=s.commit) as commit:
            result = s.commit_chunked(self.root, changes, expected=expected, max_bytes=5)
        self.assertEqual(result, {'chunks': 3, 'files': 5, 'bytes': 14})
        self.assertEqual([list(call.args[1]) for call in commit.call_args_list],
                         [['a', 'b'], ['large'], ['empty', 'c']])
        for call in commit.call_args_list:
            self.assertEqual(call.args[2], {relative: None for relative in call.args[1]})
        for relative, content in changes.items():
            self.assertEqual(s.read_bytes(self.root / relative), content)

    def test_commit_chunked_detects_expected_conflict(self):
        with s.lock(self.root):
            s.commit(self.root, {'changed': b'current'})
            changes = {'new': b'ok', 'changed': b'proposal'}
            with self.assertRaisesRegex(s.Conflict, 'external edit conflict: changed'):
                s.commit_chunked(self.root, changes, expected={'new': None, 'changed': b'stale'}, chunk_size=1)
        self.assertEqual(s.read_bytes(self.root / 'new'), b'ok')
        self.assertEqual(s.read_bytes(self.root / 'changed'), b'current')

    def test_backup_and_checkpoint_exclude_derived_index(self):
        indexes = (*DERIVED_INDEX_FILES, '索引/workspace.db-journal')
        business = {'岗位/岗位.txt': b'job', '索引/说明.txt': b'business file'}
        with s.lock(self.root):
            s.commit(self.root, {**business, **{name: b'derived' for name in indexes}})

        snapshot = self.base / 'snapshot'
        checkpoint = self.base / 'checkpoint'
        self.assertEqual(recovery.backup(self.root, snapshot)['files'], len(business))
        self.assertEqual(recovery.checkpoint(self.root, checkpoint)['files'], len(business))
        for name in indexes:
            self.assertFalse(s.exists(snapshot / name), name)
            self.assertFalse(s.exists(checkpoint / 'data' / name), name)
            # A derived file left in a snapshot is ignored during restore.
            s.atomic(snapshot / name, b'old index')
            s.atomic(checkpoint / 'data' / name, b'old index')
        restored = self.base / 'restored'
        recovery.restore(snapshot, restored)
        for name in indexes:
            self.assertFalse(s.exists(restored / name), name)

        restored_checkpoint = self.base / 'restored-checkpoint'
        s.atomic(restored_checkpoint / indexes[0], b'local index')
        recovery.restore_checkpoint(checkpoint, restored_checkpoint)
        self.assertEqual(s.read_bytes(restored_checkpoint / indexes[0]), b'local index')
        for name in indexes[1:]:
            self.assertFalse(s.exists(restored_checkpoint / name), name)
        for name, content in business.items():
            self.assertEqual(s.read_bytes(restored / name), content)
            self.assertEqual(s.read_bytes(restored_checkpoint / name), content)

        # Checkpoints created before index exclusion counted the derived files.
        descriptor = checkpoint / '.checkpoint.json'
        legacy = s.read_json(descriptor)
        legacy.pop('excludes_derived_indexes')
        legacy['files'] += len(indexes)
        legacy['bytes'] += len(indexes) * len(b'old index')
        s.atomic(descriptor, s.json_bytes(legacy))
        self.assertEqual(recovery.restore_checkpoint(checkpoint, restored_checkpoint)['restored_files'], 0)

    def test_checkpoint_derived_file_cannot_substitute_for_missing_business_file(self):
        with s.lock(self.root):
            s.commit(self.root, {'record.txt': b'content'})
        checkpoint = self.base / 'checkpoint'
        recovery.checkpoint(self.root, checkpoint)
        payload = checkpoint / 'data'
        s.unlink(payload / 'record.txt')
        s.atomic(payload / DERIVED_INDEX_FILES[0], b'content')

        restored = self.base / 'restored'
        with self.assertRaisesRegex(ValueError, 'checkpoint payload incomplete'):
            recovery.restore_checkpoint(checkpoint, restored)
        self.assertFalse(s.exists(restored))

    def test_checkpoint_restores_when_only_derived_files_exist(self):
        s.atomic(self.root / DERIVED_INDEX_FILES[0], b'index')
        checkpoint = self.base / 'checkpoint'
        descriptor = recovery.checkpoint(self.root, checkpoint)
        self.assertEqual((descriptor['files'], descriptor['bytes']), (0, 0))
        restored = self.base / 'restored'
        result = recovery.restore_checkpoint(checkpoint, restored)
        self.assertEqual(result['restored_files'], 0)
        self.assertFalse(s.exists(restored / DERIVED_INDEX_FILES[0]))

    def test_checkpoint_restore_batches_and_resumes(self):
        changes = {f'records/{index:03}.txt': b'content' for index in range(101)}
        with s.lock(self.root):
            s.commit(self.root, changes)
        checkpoint = self.base / 'checkpoint'
        recovery.checkpoint(self.root, checkpoint)
        restored = self.base / 'restored'
        commit = s.commit

        def fail_last_batch(root, changes, expected):
            if 'records/100.txt' in changes:
                raise OSError('write interrupted')
            return commit(root, changes, expected)

        with patch.object(s, 'commit', side_effect=fail_last_batch) as batch_commit:
            with self.assertRaisesRegex(OSError, 'write interrupted'):
                recovery.restore_checkpoint(checkpoint, restored)
            self.assertEqual([len(call.args[1]) for call in batch_commit.call_args_list], [100, 1])
        self.assertTrue(s.is_file(restored / '.restoring'))
        result = recovery.restore_checkpoint(checkpoint, restored)
        self.assertEqual(result['restored_files'], 1)
        self.assertFalse(s.exists(restored / '.restoring'))
        for relative, content in changes.items():
            self.assertEqual(s.read_bytes(restored / relative), content)
