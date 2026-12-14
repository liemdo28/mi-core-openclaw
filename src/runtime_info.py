"""Offline, payload-free identity for the bridge process that handled a call.

The source manifest is captured at import time. A later edit on disk must not make
an already-running process claim it has loaded that edit. This is a diagnostic
fingerprint, not a signature, proof of deployment, or gateway health check.
"""

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import platform


SERVER_VERSION = '1.2.0'
_SOURCE_FILES = ('bridge.py', 'mcp_protocol.py', 'runtime_info.py')
_PRIVATE_VARIABLES = (
    'MI_LEGACY_ROOT', 'MI_PRIVATE_STATE', 'MI_OPENCLAW_WORKSPACE',
)


def _capture_identity():
    source = Path(__file__).resolve().parent
    manifest = {}
    for name in _SOURCE_FILES:
        try:
            manifest[name] = hashlib.sha256((source / name).read_bytes()).hexdigest()
        except OSError:
            manifest[name] = None
    complete = all(value is not None for value in manifest.values())
    digest_input = '\n'.join(f'{name}:{manifest[name]}' for name in sorted(manifest))
    return {
        'server': 'mi-javis',
        'version': SERVER_VERSION,
        'pid': os.getpid(),
        'module_loaded_at_utc': datetime.now(timezone.utc).isoformat(),
        'python_version': platform.python_version(),
        'source_manifest_at_start': manifest,
        'source_digest_at_start': (
            hashlib.sha256(digest_input.encode('utf-8')).hexdigest()
            if complete else None
        ),
        'source_manifest_complete': complete,
    }


_IDENTITY = _capture_identity()


def server_identity():
    """MCP Implementation fields; no machine paths, account aliases or secrets."""
    return {
        'name': _IDENTITY['server'],
        'version': _IDENTITY['version'],
        '_meta': {
            'mi/sourceDigestAtStart': _IDENTITY['source_digest_at_start'],
            'mi/sourceManifestComplete': _IDENTITY['source_manifest_complete'],
            'mi/moduleLoadedAtUtc': _IDENTITY['module_loaded_at_utc'],
        },
    }


def runtime_info():
    """Describe this public bridge's actual scope without loading private code."""
    return {
        'build': deepcopy(_IDENTITY),
        'configuration': {
            name: {'present': bool(os.environ.get(name)), 'validation': 'NOT_RUN'}
            for name in _PRIVATE_VARIABLES
        },
        'capabilities': {
            'scope': 'THIS_MCP_BRIDGE_ONLY',
            'native_host_tools': 'NOT_INSPECTED',
            'transport': 'stdio',
            'private_adapters_included': False,
            'external_writes': False,
            'task_creation': False,
            'scheduled_execution': False,
            'production_content_workflows': False,
            'browser_workflows': 'LOCAL_SYNTHETIC_FIXTURES_ONLY',
            'excel': 'FIXED_LOCAL_SYNTHETIC_WORKBOOK_ONLY',
            'history': 'TARGETED_PRIVATE_ARCHIVE_SEARCH',
            'providers': {
                'gmail': ['oauth_verification'],
                'gmailread': ['search', 'verification'],
                'drive': ['filename_search', 'verification'],
                'asana': ['project_task_read', 'verification'],
                'github': ['allowlisted_repository_metadata', 'verification'],
            },
        },
        'verification': {
            'live_connections': 'NOT_RUN',
            'gateway_health': 'NOT_CHECKED',
            'production_acceptance': 'NOT_ESTABLISHED',
        },
        'notice': (
            'This describes the bridge process answering this request. '
            'Configured paths are not connection proof. Source hashes were '
            'captured when this module loaded, not re-read for this call. '
            'Private adapters, live accounts, gateway supervision and end-to-end '
            'workflows require separate verification.'
        ),
    }
