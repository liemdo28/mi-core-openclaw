import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / 'src' / 'runtime_info.py'


def load_info(path=SOURCE):
    spec = importlib.util.spec_from_file_location('audit_runtime_info', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RuntimeInfoTests(unittest.TestCase):
    def test_runtime_info_cli_runs_without_private_adapters(self):
        environment = dict(os.environ)
        for name in ('MI_LEGACY_ROOT', 'MI_PRIVATE_STATE', 'MI_OPENCLAW_WORKSPACE'):
            environment.pop(name, None)
        result = subprocess.run(
            [sys.executable, str(SOURCE.with_name('bridge.py')), 'runtime-info'],
            capture_output=True, text=True, encoding='utf-8', env=environment,
            timeout=10, check=True,
        )
        info = json.loads(result.stdout)
        self.assertEqual(info['build']['version'], '1.2.0')
        self.assertTrue(info['build']['source_manifest_complete'])
        self.assertFalse(info['configuration']['MI_LEGACY_ROOT']['present'])
        self.assertEqual(info['verification']['production_acceptance'], 'NOT_ESTABLISHED')

    def test_environment_values_are_not_disclosed(self):
        sentinel = 'private-path-with-secret-123456'
        with patch.dict(os.environ, {'MI_LEGACY_ROOT': sentinel}):
            info = load_info().runtime_info()
        self.assertNotIn(sentinel, json.dumps(info))
        self.assertTrue(info['configuration']['MI_LEGACY_ROOT']['present'])
        self.assertEqual(info['configuration']['MI_LEGACY_ROOT']['validation'], 'NOT_RUN')
        self.assertEqual(info['verification']['live_connections'], 'NOT_RUN')

    def test_capabilities_do_not_claim_unimplemented_actions(self):
        info = load_info().runtime_info()
        for key in ('external_writes', 'task_creation', 'scheduled_execution',
                    'production_content_workflows', 'private_adapters_included'):
            self.assertIs(info['capabilities'][key], False)

    def test_running_identity_does_not_change_when_source_is_edited(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'runtime_info.py').write_bytes(SOURCE.read_bytes())
            (root / 'bridge.py').write_text('# old bridge\n', encoding='utf-8')
            (root / 'mcp_protocol.py').write_text('# protocol\n', encoding='utf-8')
            old_process = load_info(root / 'runtime_info.py')
            before = old_process.runtime_info()['build']['source_digest_at_start']
            self.assertTrue(before)
            (root / 'bridge.py').write_text('# new bridge\n', encoding='utf-8')
            self.assertEqual(before, old_process.runtime_info()['build']['source_digest_at_start'])
            new_process = load_info(root / 'runtime_info.py')
            self.assertNotEqual(before, new_process.runtime_info()['build']['source_digest_at_start'])

    def test_missing_source_never_produces_a_complete_build_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'runtime_info.py'
            target.write_bytes(SOURCE.read_bytes())
            info = load_info(target).runtime_info()['build']
            self.assertFalse(info['source_manifest_complete'])
            self.assertIsNone(info['source_digest_at_start'])

    def test_result_mutation_cannot_alter_process_identity(self):
        module = load_info()
        original = module.runtime_info()['build']['source_manifest_at_start']['runtime_info.py']
        result = module.runtime_info()
        result['build']['source_manifest_at_start']['runtime_info.py'] = 'forged'
        self.assertEqual(original, module.runtime_info()['build']['source_manifest_at_start']['runtime_info.py'])


if __name__ == '__main__':
    unittest.main()
