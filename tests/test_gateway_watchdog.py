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
function Invoke-RestMethod([string]$Uri) {
    if ($Uri.EndsWith('/healthz')) {
        if ($Scenario -eq 'liveness-only') { return @{ok=$true; status='live'} }
        return @{ok=$false}
    }
    if ($Scenario -in @('ready', 'rpc-failure')) { return @{ready=$true} }
    return @{ready=$false}
}
function Test-OpenClaw {
    if ($env:OPENCLAW_STATE_DIR -ne $Root) { throw 'Wrong state profile' }
    if ($Scenario -in @('ready', 'readiness-failure')) {
        $global:LASTEXITCODE = 0
        return '{"ok":true}'
    }
    else { $global:LASTEXITCODE = 1 }
}
function Get-NetTCPConnection {
    if ($Scenario -eq 'listener') { return @{LocalPort=27891; OwningProcess=999} }
    if ($Scenario -eq 'stuck-listener') { return @{LocalPort=27891; OwningProcess=123} }
}
function Get-CimInstance {
    if ($Scenario -in @('starting', 'new-process', 'stuck-listener')) {
        $created = if ($Scenario -eq 'new-process') { [datetime]'2026-12-14T08:00:00' } else { [datetime]'2026-12-14T07:00:00' }
        return @{CommandLine='node.exe dist/index.js gateway --port 27891'; ProcessId=123; CreationDate=$created}
    }
}
function Start-Process { Add-Content (Join-Path $Root 'launches') 'start' }
function Test-Alert([string]$Kind, [string]$Detail) {
    if (Test-Path (Join-Path $Root 'alert-fails')) { throw 'delivery failed' }
    if (Test-Path (Join-Path $Root 'alert-exit')) { $global:LASTEXITCODE = 4; return }
    Add-Content (Join-Path $Root 'alerts') $Kind
}
& $Watchdog -Port 27891 -StateDirectory $Root -Launcher (Join-Path $Root 'launcher.vbs') -OpenClawExecutable Test-OpenClaw -AlertCommand Test-Alert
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

    def alerts(self):
        path = self.root / "alerts"
        return path.read_text().splitlines() if path.exists() else []

    def test_stuck_process_alerts_once_then_reports_recovery(self):
        self.watchdog("starting", "holding launch (1)", 2)
        self.watchdog("starting", "holding launch (2)", 2)
        self.assertEqual(self.alerts(), [])
        self.watchdog("starting", "ALERT unresponsive Gateway", 2)
        self.watchdog("starting", "holding launch (4)", 2)
        self.assertEqual(self.alerts(), ["stuck"])
        self.watchdog("ready", "RECOVERED notice sent")
        self.assertEqual(self.alerts(), ["stuck", "recovered"])
        self.watchdog("ready", "PASS readiness and RPC")
        self.assertEqual(self.alerts(), ["stuck", "recovered"])
        self.assertFalse((self.root / "launches").exists())

    def test_open_port_resets_hold_count(self):
        self.watchdog("starting", "holding launch (1)", 2)
        self.watchdog("starting", "holding launch (2)", 2)
        self.watchdog("listener", "holding launch", 2)
        self.watchdog("starting", "holding launch (1)", 2)
        self.assertEqual(self.alerts(), [])

    def test_responsive_gateway_clears_stuck_count_without_restarting(self):
        self.watchdog("stuck-listener", "holding launch (1)", 2)
        self.watchdog("stuck-listener", "holding launch (2)", 2)
        self.watchdog("readiness-failure", "RPC passed; Gateway is responsive", 2)
        self.watchdog("stuck-listener", "holding launch (1)", 2)
        self.watchdog("liveness-only", "liveness passed", 2)
        self.watchdog("stuck-listener", "holding launch (1)", 2)
        self.assertFalse((self.root / "launches").exists())
        self.assertEqual(self.alerts(), [])

    def test_listener_that_owns_port_can_be_unresponsive(self):
        for failure in (1, 2):
            self.watchdog("stuck-listener", f"holding launch ({failure})", 2)
        self.watchdog("stuck-listener", "ALERT unresponsive Gateway", 2)
        self.assertEqual(self.alerts(), ["stuck"])
        self.assertFalse((self.root / "launches").exists())

    def test_new_process_with_same_pid_resets_stuck_count(self):
        self.watchdog("starting", "holding launch (1)", 2)
        self.watchdog("starting", "holding launch (2)", 2)
        self.watchdog("new-process", "holding launch (1)", 2)
        self.assertEqual(self.alerts(), [])

    def test_failed_alert_is_retried(self):
        (self.root / "alert-fails").touch()
        for _ in range(2):
            self.watchdog("starting", "holding launch", 2)
        self.watchdog("starting", "notice failed", 2)
        (self.root / "alert-fails").unlink()
        (self.root / "alert-exit").touch()
        self.watchdog("starting", "notice failed (exit 4)", 2)
        (self.root / "alert-exit").unlink()
        self.watchdog("starting", "notice sent", 2)
        self.watchdog("starting", "holding launch (6)", 2)
        self.assertEqual(self.alerts(), ["stuck"])
