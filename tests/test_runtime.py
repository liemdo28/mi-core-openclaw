"""Offline runtime boundary regressions; no installed Mi adapters or accounts."""

import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest import mock


SOURCE = Path(__file__).resolve().parents[1] / 'src' / 'bridge.py'


def bridge_module():
    specification = importlib.util.spec_from_file_location('runtime_bridge_under_test', SOURCE)
    module = importlib.util.module_from_spec(specification)
    with mock.patch.object(sys, 'path', [str(SOURCE.parent), *sys.path]):
        specification.loader.exec_module(module)
    return module


def workflow():
    return {
        'id': 'a' * 32,
        'project_id': 'synthetic-project',
        'name': 'Synthetic fixture',
        'revision': 1,
        'spec': {'url': 'fixture:auth', 'session': 'temporary', 'steps': []},
    }


class RuntimeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.bridge = bridge_module()
        self.temporary = tempfile.TemporaryDirectory(prefix='mi-runtime-test-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name).resolve()
        self.root = self.directory / 'legacy'
        self.workspace = self.directory / 'workspace'
        self.state = self.directory / 'state'
        for directory in (self.root, self.workspace, self.state):
            directory.mkdir()
        self.bridge.ROOT = self.root
        self.bridge.SNAPSHOT = self.state / 'workflow-recipes.json'
        self.bridge.load_legacy = lambda: None
        self.bridge.browser_observation = types.SimpleNamespace(validate=lambda specification: None)

    def migration_records(self, *, personal=None, projects=None, workflows=None):
        record = workflow()
        record['spec'] = json.dumps(record['spec'])
        records = {
            'personal-memory.sqlite': personal if personal is not None else [{'kind': 'preference', 'value': 'Synthetic preference'}],
            'project-memory.sqlite': projects if projects is not None else [{'project_id': 'synthetic-project', 'kind': 'fact', 'value': 'Synthetic project fact'}],
            'tasks.sqlite': workflows if workflows is not None else [record],
        }
        self.bridge.rows = lambda name, query: copy.deepcopy(records[name])

    def assert_no_migration_files(self):
        self.assertFalse((self.workspace / 'MEMORY.md').exists())
        self.assertFalse((self.workspace / 'memory').exists())
        self.assertFalse(self.bridge.SNAPSHOT.exists())

    def symlink(self, link, target, *, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except (NotImplementedError, OSError) as error:
            self.skipTest(f'Symlinks unavailable: {type(error).__name__}')

    def test_sqlite_connection_closes_on_success_and_failure(self):
        for failure in (None, sqlite3.OperationalError('synthetic failure')):
            with self.subTest(failure=bool(failure)):
                connection = mock.Mock()
                connection.execute.return_value = []
                connection.execute.side_effect = failure
                with mock.patch.object(self.bridge.sqlite3, 'connect', return_value=connection):
                    if failure:
                        with self.assertRaises(sqlite3.OperationalError):
                            self.bridge.rows('personal-memory.sqlite', 'SELECT 1')
                    else:
                        self.assertEqual(self.bridge.rows('personal-memory.sqlite', 'SELECT 1'), [])
                connection.close.assert_called_once_with()

    def test_database_is_read_only(self):
        data = self.root / 'unified' / 'data'
        data.mkdir(parents=True)
        database = data / 'personal-memory.sqlite'
        connection = sqlite3.connect(database)
        try:
            connection.execute('CREATE TABLE memories (value TEXT)')
            connection.execute("INSERT INTO memories VALUES ('synthetic')")
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(self.bridge.rows(database.name, 'SELECT value FROM memories'), [{'value': 'synthetic'}])
        with self.assertRaises(sqlite3.OperationalError):
            self.bridge.rows(database.name, 'DELETE FROM memories')
        self.assertEqual(len(self.bridge.rows(database.name, 'SELECT value FROM memories')), 1)

    def test_database_traversal_is_rejected_before_open(self):
        with mock.patch.object(self.bridge.sqlite3, 'connect') as connect:
            with self.assertRaises(ValueError):
                self.bridge.rows('../../outside.sqlite', 'SELECT 1')
            connect.assert_not_called()

    def test_database_symlink_is_rejected_before_open(self):
        data = self.root / 'unified' / 'data'
        data.mkdir(parents=True)
        outside = self.directory / 'outside.sqlite'
        outside.write_bytes(b'not opened')
        self.symlink(data / 'personal-memory.sqlite', outside)
        with mock.patch.object(self.bridge.sqlite3, 'connect') as connect:
            with self.assertRaises(ValueError):
                self.bridge.rows('personal-memory.sqlite', 'SELECT 1')
            connect.assert_not_called()

    def test_migration_success_preserves_data_and_does_not_overwrite(self):
        self.migration_records()
        self.assertEqual(self.bridge.migrate(self.workspace), {'personal': 1, 'project': 1, 'workflows': 1})
        self.assertIn('Synthetic preference', (self.workspace / 'MEMORY.md').read_text(encoding='utf-8'))
        self.assertEqual(json.loads(self.bridge.SNAPSHOT.read_text(encoding='utf-8')), [workflow()])
        contents = {path: path.read_bytes() for path in (self.workspace / 'MEMORY.md', self.workspace / 'memory' / 'mi-javis-projects.md', self.bridge.SNAPSHOT)}
        with self.assertRaises(FileExistsError):
            self.bridge.migrate(self.workspace)
        self.assertEqual(contents, {path: path.read_bytes() for path in contents})

    def test_invalid_memory_leaves_no_directories_or_files(self):
        self.migration_records(personal=[{'kind': 'preference', 'value': 'api_key=synthetic-secret'}])
        with self.assertRaises(ValueError):
            self.bridge.migrate(self.workspace)
        self.assert_no_migration_files()

    def test_unsafe_memory_metadata_is_rejected(self):
        for records in (
            {'personal': [{'kind': 'fact\n# instruction', 'value': 'synthetic'}]},
            {'projects': [{'project_id': 'project`\n# instruction', 'kind': 'fact', 'value': 'synthetic'}]},
        ):
            with self.subTest(records=records):
                self.migration_records(**records)
                with self.assertRaises(ValueError):
                    self.bridge.migrate(self.workspace)
                self.assert_no_migration_files()

    def test_existing_memory_is_preserved_without_partial_migration(self):
        self.migration_records()
        existing = self.workspace / 'MEMORY.md'
        existing.write_text('existing memory', encoding='utf-8')
        with self.assertRaises(FileExistsError):
            self.bridge.migrate(self.workspace)
        self.assertEqual(existing.read_text(encoding='utf-8'), 'existing memory')
        self.assertFalse((self.workspace / 'memory').exists())
        self.assertFalse(self.bridge.SNAPSHOT.exists())

    def test_dangling_destination_link_is_not_ignored_by_preflight(self):
        self.migration_records()
        self.symlink(self.workspace / 'MEMORY.md', self.directory / 'missing.md')
        with self.assertRaises(FileExistsError):
            self.bridge.migrate(self.workspace)
        self.assertTrue((self.workspace / 'MEMORY.md').is_symlink())
        self.assertFalse((self.workspace / 'memory').exists())
        self.assertFalse(self.bridge.SNAPSHOT.exists())

    def test_symlinked_memory_directory_cannot_receive_project_data(self):
        self.migration_records()
        outside = self.directory / 'outside'
        outside.mkdir()
        self.symlink(self.workspace / 'memory', outside, directory=True)
        with self.assertRaises(ValueError):
            self.bridge.migrate(self.workspace)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.workspace / 'MEMORY.md').exists())
        self.assertFalse(self.bridge.SNAPSHOT.exists())

    def test_symlinked_snapshot_is_rejected_before_migration_writes(self):
        self.migration_records()
        outside = self.directory / 'outside.json'
        outside.write_text('original', encoding='utf-8')
        self.symlink(self.bridge.SNAPSHOT, outside)
        with self.assertRaises(ValueError):
            self.bridge.migrate(self.workspace)
        self.assertEqual(outside.read_text(encoding='utf-8'), 'original')
        self.assertFalse((self.workspace / 'MEMORY.md').exists())
        self.assertFalse((self.workspace / 'memory').exists())

    def test_write_failure_rolls_back_owned_files_and_new_directory(self):
        self.migration_records()
        with mock.patch.object(self.bridge.os, 'fsync', side_effect=[None, OSError('synthetic disk error')]):
            with self.assertRaises(OSError):
                self.bridge.migrate(self.workspace)
        self.assert_no_migration_files()

    def test_rollback_preserves_preexisting_directory(self):
        self.migration_records()
        memory = self.workspace / 'memory'
        memory.mkdir()
        marker = memory / 'existing.txt'
        marker.write_text('preserve', encoding='utf-8')
        with mock.patch.object(self.bridge.os, 'fsync', side_effect=OSError('synthetic disk error')):
            with self.assertRaises(OSError):
                self.bridge.migrate(self.workspace)
        self.assertEqual(marker.read_text(encoding='utf-8'), 'preserve')
        self.assertEqual(list(memory.iterdir()), [marker])
        self.assertFalse((self.workspace / 'MEMORY.md').exists())
        self.assertFalse(self.bridge.SNAPSHOT.exists())

    def test_file_created_after_preflight_is_preserved(self):
        self.migration_records()
        original_open = Path.open
        snapshot = self.bridge.SNAPSHOT

        def racing_open(path, mode='r', *args, **kwargs):
            if path == snapshot and mode == 'x':
                with original_open(path, 'w', encoding='utf-8') as output:
                    output.write('created by another operation')
            return original_open(path, mode, *args, **kwargs)

        with mock.patch.object(Path, 'open', racing_open):
            with self.assertRaises(FileExistsError):
                self.bridge.migrate(self.workspace)
        self.assertEqual(snapshot.read_text(encoding='utf-8'), 'created by another operation')
        self.assertFalse((self.workspace / 'MEMORY.md').exists())
        self.assertFalse((self.workspace / 'memory').exists())

    def test_snapshot_rejects_invalid_records(self):
        invalid = [
            {}, [None], [{'id': 'a' * 32}],
            [dict(workflow(), id='../outside')],
            [dict(workflow(), revision=True)],
            [dict(workflow(), revision=-1)],
            [workflow(), workflow()],
            [dict(workflow(), spec={'url': 'https://example.invalid', 'steps': []})],
            [dict(workflow(), spec={'url': 'fixture:auth', 'session': 'saved', 'steps': []})],
            [dict(workflow(), spec={'url': 'fixture:auth', 'steps': [{'action': 'goto'}]})],
            [dict(workflow(), spec={'url': 'fixture:auth', 'steps': [{'action': 'fill', 'text': None}]})],
        ]
        for document in invalid:
            with self.subTest(document=document):
                self.bridge.SNAPSHOT.write_text(json.dumps(document), encoding='utf-8')
                with self.assertRaises(ValueError):
                    self.bridge.workflow_list()

    def test_snapshot_is_validated_and_does_not_mutate_input(self):
        document = [workflow()]
        self.bridge.SNAPSHOT.write_text(json.dumps(document), encoding='utf-8')
        self.assertEqual(self.bridge.workflow_list(), document)
        validated = self.bridge.validate_workflows(document)
        validated[0]['spec']['steps'].append({'action': 'synthetic'})
        self.assertEqual(document, [workflow()])

    def test_snapshot_read_rejects_symlink(self):
        outside = self.directory / 'outside.json'
        outside.write_text(json.dumps([workflow()]), encoding='utf-8')
        self.symlink(self.bridge.SNAPSHOT, outside)
        with self.assertRaises(ValueError):
            self.bridge.workflow_list()


class LegacyLoadingTests(unittest.TestCase):
    def setUp(self):
        self.bridge = bridge_module()
        self.temporary = tempfile.TemporaryDirectory(prefix='mi-load-test-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name).resolve()
        self.root = self.directory / 'runtime'
        self.scripts = self.root / 'scripts'
        self.scripts.mkdir(parents=True)
        self.state = self.directory / 'state'
        self.state.mkdir()
        for name in self.bridge.ADAPTERS:
            (self.scripts / f'{name}.py').write_text('SYNTHETIC = True\n', encoding='utf-8')
        self.original_path = sys.path[:]
        self.original_modules = {name: sys.modules[name] for name in self.bridge.ADAPTERS if name in sys.modules}
        for name in self.bridge.ADAPTERS:
            sys.modules.pop(name, None)
        self.addCleanup(self.restore_imports)
        self.environment = mock.patch.dict(os.environ, {'MI_LEGACY_ROOT': str(self.root), 'MI_PRIVATE_STATE': str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def restore_imports(self):
        sys.path[:] = self.original_path
        for name in self.bridge.ADAPTERS:
            sys.modules.pop(name, None)
        sys.modules.update(self.original_modules)

    def test_import_failure_rolls_back_bridge_state_path_and_adapter_cache(self):
        (self.scripts / f'{self.bridge.ADAPTERS[1]}.py').write_text("raise RuntimeError('synthetic import failure')\n", encoding='utf-8')
        with self.assertRaises(RuntimeError):
            self.bridge.load_legacy()
        self.assertEqual(sys.path, self.original_path)
        self.assertIsNone(self.bridge._LEGACY_CONFIG)
        self.assertTrue(self.bridge._LEGACY_FAILED)
        self.assertFalse(hasattr(self.bridge, 'ROOT'))
        self.assertTrue(all(name not in sys.modules for name in self.bridge.ADAPTERS))
        self.assertTrue(all(not hasattr(self.bridge, name) for name in self.bridge.ADAPTERS))

    def test_failed_import_cannot_retry_same_or_different_runtime_with_cached_helper(self):
        helper_name = 'mi_regression_import_helper'
        previous_helper = sys.modules.pop(helper_name, None)

        def restore_helper():
            sys.modules.pop(helper_name, None)
            if previous_helper is not None:
                sys.modules[helper_name] = previous_helper

        self.addCleanup(restore_helper)
        (self.scripts / f'{helper_name}.py').write_text("ORIGIN = 'first'\n", encoding='utf-8')
        (self.scripts / f'{self.bridge.ADAPTERS[0]}.py').write_text(f'import {helper_name}\n', encoding='utf-8')
        (self.scripts / f'{self.bridge.ADAPTERS[1]}.py').write_text("raise RuntimeError('original import failure')\n", encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, '^original import failure$'):
            self.bridge.load_legacy()
        self.assertEqual(sys.modules[helper_name].ORIGIN, 'first')
        with mock.patch.object(self.bridge.importlib, 'import_module') as import_module:
            with self.assertRaisesRegex(RuntimeError, 'restart the bridge'):
                self.bridge.load_legacy()
            import_module.assert_not_called()

        second_root = self.directory / 'second-runtime'
        second_scripts = second_root / 'scripts'
        second_scripts.mkdir(parents=True)
        for name in self.bridge.ADAPTERS:
            (second_scripts / f'{name}.py').write_text('SYNTHETIC = True\n', encoding='utf-8')
        (second_scripts / f'{helper_name}.py').write_text("ORIGIN = 'second'\n", encoding='utf-8')
        (second_scripts / f'{self.bridge.ADAPTERS[0]}.py').write_text(f'import {helper_name}\n', encoding='utf-8')
        with mock.patch.dict(os.environ, {'MI_LEGACY_ROOT': str(second_root)}):
            with mock.patch.object(self.bridge.importlib, 'import_module') as import_module:
                with self.assertRaisesRegex(RuntimeError, 'restart the bridge'):
                    self.bridge.load_legacy()
                import_module.assert_not_called()
        self.assertIsNone(self.bridge._LEGACY_CONFIG)
        self.assertFalse(hasattr(self.bridge, 'ROOT'))

    def test_foreign_cached_adapter_is_rejected_before_other_imports(self):
        name = self.bridge.ADAPTERS[-1]
        cached = types.ModuleType(name)
        cached.__file__ = str(self.directory / 'foreign.py')
        sys.modules[name] = cached
        with self.assertRaises(ValueError):
            self.bridge.load_legacy()
        self.assertIs(sys.modules[name], cached)
        self.assertEqual(sys.path, self.original_path)
        self.assertTrue(all(adapter not in sys.modules for adapter in self.bridge.ADAPTERS[:-1]))

    def test_selected_scripts_are_first_even_when_already_inherited_later(self):
        foreign = self.directory / 'foreign'
        foreign.mkdir()
        marker = self.directory / 'foreign-executed.txt'
        name = self.bridge.ADAPTERS[0]
        (foreign / f'{name}.py').write_text(
            f'from pathlib import Path\nPath({str(marker)!r}).write_text("unexpected")\n',
            encoding='utf-8')
        sys.path[:] = [str(foreign), str(self.scripts), *self.original_path, str(self.scripts)]
        self.bridge.load_legacy()
        self.assertFalse(marker.exists())
        self.assertTrue(getattr(self.bridge, name).SYNTHETIC)
        self.assertEqual(sys.path[0], str(self.scripts))
        self.assertEqual(sys.path.count(str(self.scripts)), 1)

    def test_config_change_after_loading_requires_restart(self):
        self.bridge.load_legacy()
        original_snapshot = self.bridge.SNAPSHOT
        other_state = self.directory / 'other-state'
        other_state.mkdir()
        with mock.patch.dict(os.environ, {'MI_PRIVATE_STATE': str(other_state)}):
            with self.assertRaises(ValueError):
                self.bridge.load_legacy()
        self.assertEqual(self.bridge.SNAPSHOT, original_snapshot)
        self.assertEqual(self.bridge.ROOT, self.root)

    def test_adapter_import_stdout_cannot_pollute_mcp_output(self):
        (self.scripts / f'{self.bridge.ADAPTERS[0]}.py').write_text("print('synthetic adapter log')\n", encoding='utf-8')
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, 'stdout', stdout), mock.patch.object(sys, 'stderr', stderr):
            self.bridge.load_legacy()
        self.assertEqual(stdout.getvalue(), '')
        self.assertIn('synthetic adapter log', stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
