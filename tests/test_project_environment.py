"""Synthetic project environment separation; never send a real notification."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src import raw_job as project


class ProjectEnvironmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mi-project-environment-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.production_state = self.root / 'production-state'
        self.production_export = self.root / 'production-export'
        for name, value in {
            'DEFAULT_STATE': self.production_state,
            'DEFAULT_EXPORT': self.production_export,
            'STATE': self.root / 'sandbox-state',
            'EXPORT': self.root / 'sandbox-export',
            'FAKE': True, 'IS_PROD': False, 'ENV': 'untrusted-old-label',
            'NOTIFY': 'telegram:synthetic-never-sent',
        }.items():
            replacement = patch.object(project, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)

    def symlink(self, link, target):
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f'Symlink unavailable: {type(error).__name__}')

    def test_fake_production_rejected_before_database_write(self):
        with patch.object(project, 'STATE', self.production_state), patch.object(project.sqlite3, 'connect') as connect:
            with self.assertRaises(ValueError):
                project.db()
            connect.assert_not_called()
        self.assertFalse(self.production_state.exists())

    def test_fake_production_rejected_before_provider_or_artifact_action(self):
        target = self.root / 'image.png'
        with patch.object(project, 'STATE', self.production_state), \
                patch.object(project, 'urlopen') as network, \
                patch.object(project.subprocess, 'run') as command:
            for action in (
                lambda: project.ask_mi('synthetic', 'synthetic-session'),
                lambda: project.make_image('synthetic', target),
                lambda: project.produce({}, 1, self.root / 'draft', '', {}, ''),
            ):
                with self.assertRaises(ValueError):
                    action()
            network.assert_not_called()
            command.assert_not_called()
        self.assertFalse(target.exists())
        self.assertFalse((self.root / 'draft').exists())

    def test_relative_state_and_export_are_rejected_without_creation(self):
        for name in ('STATE', 'EXPORT'):
            with self.subTest(name=name), patch.object(project, name, Path('relative-project-directory')):
                with self.assertRaises(ValueError):
                    project.validate_environment()

    def test_symlinked_state_and_export_parents_are_rejected(self):
        real = self.root / 'real'
        real.mkdir()
        alias = self.root / 'alias'
        self.symlink(alias, real)
        for name in ('STATE', 'EXPORT'):
            with self.subTest(name=name), patch.object(project, name, alias / 'child'):
                with self.assertRaises(ValueError):
                    project.validate_environment()
        self.assertFalse((real / 'child').exists())

    def test_state_alias_to_production_is_rejected_before_write(self):
        self.production_state.mkdir()
        alias = self.root / 'production-alias'
        self.symlink(alias, self.production_state)
        with patch.object(project, 'STATE', alias), patch.object(project.sqlite3, 'connect') as connect:
            with self.assertRaises(ValueError):
                project.db()
            connect.assert_not_called()
        self.assertEqual(list(self.production_state.iterdir()), [])

    def test_sandbox_export_cannot_overwrite_production_or_other_sandbox(self):
        forbidden = (self.production_export, self.root,
                     self.production_export / 'articles',
                     self.production_export / '_thu',
                     self.production_export / '_thu' / 'another-state')
        for export in forbidden:
            with self.subTest(export=export), patch.object(project, 'EXPORT', export):
                with self.assertRaises(ValueError):
                    project.validate_environment()
        self.assertFalse(self.production_export.exists())

    def test_reserved_sandbox_namespace_and_explicit_private_export_are_allowed(self):
        reserved = self.production_export / '_thu' / project.state_key(project.STATE)
        for export in (reserved, reserved / 'mobile', self.root / 'explicit-private-export'):
            with self.subTest(export=export), patch.object(project, 'EXPORT', export):
                result = project.validate_environment()
                self.assertFalse(result['production'])
                self.assertFalse(export.exists())

    def test_environment_identity_ignores_override_and_tracks_canonical_state(self):
        with patch.dict(os.environ, {'RAW_ENV': 'prod'}):
            first = project.validate_environment()['environment']
            self.assertTrue(first.startswith('sandbox-'))
            self.assertEqual(first, 'sandbox-' + project.state_key(project.STATE))
            with patch.object(project, 'STATE', self.root / 'another-state'):
                self.assertNotEqual(first, project.validate_environment()['environment'])
        with patch.object(project, 'STATE', self.production_state), patch.object(project, 'FAKE', False):
            self.assertEqual(project.validate_environment()['environment'], 'prod')

    def test_fake_mode_never_sends_even_with_explicit_notification_target(self):
        with patch.dict(os.environ, {'RAW_NOTIFY': 'telegram:synthetic-never-sent'}), \
                patch.object(project.subprocess, 'run') as command, \
                patch.object(project, 'db') as database:
            self.assertEqual(project.notify('synthetic notification'), 'off')
            command.assert_not_called()
            database.assert_not_called()

    def test_invalid_real_notification_environment_rejects_before_send(self):
        with patch.object(project, 'FAKE', False), \
                patch.object(project, 'EXPORT', self.production_export), \
                patch.object(project.subprocess, 'run') as command:
            with self.assertRaises(ValueError):
                project.notify('synthetic notification')
            command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
