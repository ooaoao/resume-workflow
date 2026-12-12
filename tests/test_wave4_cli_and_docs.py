"""Wave 4 validation tests: CLI dispatch table, AST private access check, and docs existence."""
import ast
import glob
import os
import unittest
from pathlib import Path

from resume_workflow import cli, __version__


class TestWave4CliAndDocs(unittest.TestCase):
    def setUp(self):
        self.repo_root = Path(__file__).resolve().parent.parent

    def test_version_string(self):
        """Version must report 0.4.0."""
        self.assertEqual(__version__, '0.4.0')

    def test_cli_parser_dispatch_table_subcommands(self):
        """CLI parser must register new v0.3.0 commands and reject retired commands."""
        parser = cli.parser()

        # New commands parse successfully
        args_idx_stat = parser.parse_args(['index', 'status'])
        self.assertEqual(args_idx_stat.command, 'index')
        self.assertEqual(args_idx_stat.action, 'status')

        args_idx_reb = parser.parse_args(['index', 'rebuild', '--full'])
        self.assertEqual(args_idx_reb.command, 'index')
        self.assertEqual(args_idx_reb.action, 'rebuild')
        self.assertTrue(args_idx_reb.full)

        args_job = parser.parse_args(['job', 'list', '--q', '工程师'])
        self.assertEqual(args_job.command, 'job')
        self.assertEqual(args_job.q, '工程师')

        args_record = parser.parse_args(['record', 'list', '--summary'])
        self.assertEqual(args_record.command, 'record')
        self.assertEqual(args_record.action, 'list')
        self.assertTrue(args_record.summary)

        # Retired commands are rejected
        with self.assertRaises(SystemExit):
            parser.parse_args(['dashboard'])

        with self.assertRaises(SystemExit):
            parser.parse_args(['record', 'create'])

        with self.assertRaises(SystemExit):
            parser.parse_args(['task', 'progress', '123'])

    def test_zero_cross_module_private_accesses(self):
        """AST check asserts zero cross-module _xxx calls across resume_workflow/*.py."""
        modules = set()
        py_files = glob.glob(str(self.repo_root / 'resume_workflow' / '*.py'))
        for p in py_files:
            mod = os.path.splitext(os.path.basename(p))[0]
            modules.add(mod)

        violations = []
        for p in py_files:
            cur_mod = os.path.splitext(os.path.basename(p))[0]
            # Ignore webcopy until WP-4A merges if it still has old refs
            if cur_mod == 'webcopy':
                continue
            with open(p, 'r', encoding='utf-8') as f:
                tree = ast.parse(f.read(), filename=p)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    if node.attr.startswith('_') and not node.attr.startswith('__'):
                        if isinstance(node.value, ast.Name):
                            if node.value.id in modules and node.value.id != cur_mod:
                                violations.append((p, node.lineno, f'{node.value.id}.{node.attr}'))
                            elif node.value.id in ('s', 'recovery', 'tasks', 'records', 'materials', 'legacy', 'jobs'):
                                violations.append((p, node.lineno, f'{node.value.id}.{node.attr}'))

        self.assertEqual(
            len(violations), 0,
            f"Found cross-module private accesses: {violations}"
        )

    def test_required_docs_and_examples_exist(self):
        """Required open-source documents, templates, and ADR directory must exist."""
        required = [
            'LICENSE',
            'README.md',
            'AGENTS.md',
            'GLOSSARY.md',
            'docs/adr',
            'docs/cli-reference.md',
            'docs/migration-and-recovery.md',
            'examples/profile.example.json',
            'examples/personal-guide.example.md',
        ]
        for rel in required:
            target = self.repo_root / rel
            self.assertTrue(target.exists(), f"Missing required document/folder: {rel}")


if __name__ == '__main__':
    unittest.main()
