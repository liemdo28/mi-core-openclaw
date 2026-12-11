import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")
WATCHDOG = Path(__file__).resolve().parents[1] / "scripts" / "gateway-watchdog.ps1"
HARNESS = r"""
param([string]$Watchdog, [string]$Root, [string]$Scenario)
$ErrorActionPreference = 'Stop'
function Invoke-RestMethod {
    if ($Scenario -in @('ready', 'rpc-failure')) { return @{ready=$true} }
    return @{ready=$false}
}
function Test-OpenClaw {
    if ($env:OPENCLAW_STATE_DIR -ne $Root) { throw 'Wrong state profile' }
    if ($Scenario -eq 'ready') { $global:LASTEXITCODE = 0 }
    else { $global:LASTEXITCODE = 1 }
}
function Get-NetTCPConnection {
    if ($Scenario -eq 'listener') { return @{LocalPort=27891} }
}
function Get-CimInstance {
    if ($Scenario -eq 'starting') {
        return @{CommandLine='node.exe dist/index.js gateway --port 27891'}
    }
}
function Start-Process { Add-Content (Join-Path $Root 'launches') 'start' }
& $Watchdog -Port 27891 -StateDirectory $Root -Launcher (Join-Path $Root 'launcher.vbs') -OpenClawExecutable Test-OpenClaw
exit $LASTEXITCODE
"""


@unittest.skipUnless(os.name == "nt" and POWERSHELL, "Windows PowerShell required")
class GatewayWatchdogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.harness = self.root / "watchdog-harness.ps1"
        self.harness.write_text(HARNESS, encoding="ascii")
        (self.root / "launcher.vbs").touch()

    def watchdog(self, scenario, expected_message, exit_code=0):
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
             str(self.harness), str(WATCHDOG), str(self.root), scenario],
            capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(result.returncode, exit_code, result.stdout + result.stderr)
        self.assertIn(expected_message, result.stdout)

    def test_maintenance_holds_offline(self):
        (self.root / "gateway-maintenance.flag").touch()
        self.watchdog("offline", "SKIP maintenance")
        self.assertFalse((self.root / "launches").exists())

    def test_failed_rpc_and_occupied_port_do_not_launch(self):
        self.watchdog("ready", "PASS readiness and RPC")
        self.watchdog("rpc-failure", "RPC failed", 2)
        self.watchdog("listener", "holding launch", 2)
        self.watchdog("starting", "holding launch", 2)
        self.assertFalse((self.root / "launches").exists())

    def test_backoff_persists_across_invocations(self):
        self.watchdog("offline", "START requested")
        self.watchdog("offline", "SKIP restart backoff")
        self.assertEqual((self.root / "launches").read_text().splitlines(), ["start"])
