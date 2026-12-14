param(
    [Parameter(Mandatory = $true)][ValidateRange(1024, 65535)][int]$Port,
    [Parameter(Mandatory = $true)][string]$StateDirectory,
    [Parameter(Mandatory = $true)][string]$Launcher,
    [string]$OpenClawExecutable = 'openclaw',
    [ValidateRange(30, 3600)][int]$BackoffSeconds = 300,
    [ValidateRange(1, 100)][int]$AlertAfter = 3,
    [string]$AlertCommand = ''
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $StateDirectory).Path
$marker = Join-Path $root 'gateway-maintenance.flag'
$attempt = Join-Path $root 'gateway-watchdog-attempt.txt'
$holdCount = Join-Path $root 'gateway-watchdog-hold.txt'
$alerted = Join-Path $root 'gateway-watchdog-alerted.flag'
$baseUrl = "http://127.0.0.1:$Port"
$wsUrl = "ws://127.0.0.1:$Port"
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $bytes = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))
} finally { $sha.Dispose() }
$mutexId = [BitConverter]::ToString($bytes).Replace('-', '')
$lock = [Threading.Mutex]::new($false, "Global\MiGatewayWatchdog-$mutexId")
$held = $false

function Get-GatewayReady {
    try {
        $reply = Invoke-RestMethod -Uri "$baseUrl/readyz" -TimeoutSec 3
        return ($reply.ready -eq $true)
    } catch { return $false }
}

function Test-GatewayLive {
    try {
        $reply = Invoke-RestMethod -Uri "$baseUrl/healthz" -TimeoutSec 3
        return ($reply.ok -eq $true -and $reply.status -eq 'live')
    } catch { return $false }
}

function Test-GatewayRpc {
    $previousState = $env:OPENCLAW_STATE_DIR
    $previousConfig = $env:OPENCLAW_CONFIG_PATH
    try {
        $env:OPENCLAW_STATE_DIR = $root
        $env:OPENCLAW_CONFIG_PATH = Join-Path $root 'openclaw.json'
        $response = & $OpenClawExecutable gateway call health --expect-url $wsUrl --timeout 8000 --json 2>$null
        return ($LASTEXITCODE -eq 0 -and ($response | ConvertFrom-Json).ok -eq $true)
    } catch {
        return $false
    } finally {
        $env:OPENCLAW_STATE_DIR = $previousState
        $env:OPENCLAW_CONFIG_PATH = $previousConfig
    }
}

function Clear-Hold { Remove-Item -LiteralPath $holdCount -Force -ErrorAction SilentlyContinue }

function Send-Alert([string]$Kind, [string]$Detail) {
    if (!$AlertCommand) { return 'not configured' }
    try {
        $global:LASTEXITCODE = 0
        & $AlertCommand $Kind $Detail | Out-Null
        if ($LASTEXITCODE -ne 0) { return "failed (exit $LASTEXITCODE)" }
        return 'sent'
    } catch {
        return ('failed (' + $_.Exception.GetType().Name + ')')
    }
}

try {
    try { $held = $lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $held = $true }
    if (!$held) { Write-Output 'SKIP overlapping watchdog invocation'; exit 0 }
    if (Test-Path -LiteralPath $marker) { Write-Output 'SKIP maintenance'; exit 0 }

    $ready = Get-GatewayReady
    $rpc = Test-GatewayRpc
    if ($ready -or $rpc -or (Test-GatewayLive)) {
        Clear-Hold
        if ($ready -and $rpc) {
            Write-Output 'PASS readiness and RPC'
            if (Test-Path -LiteralPath $alerted) {
                $sent = Send-Alert 'recovered' "port $Port"
                if ($sent -ne 'sent' -and $sent -ne 'not configured') {
                    Write-Output "RECOVERED notice $sent; will retry"
                } else {
                    Remove-Item -LiteralPath $alerted -Force
                    Write-Output "RECOVERED notice $sent"
                }
            }
            exit 0
        }
        if ($rpc) {
            Write-Output 'DEGRADED readiness failed; RPC passed; Gateway is responsive'
        } elseif ($ready) {
            Write-Output 'DEGRADED ready endpoint passed but RPC failed; Gateway is responsive'
        } else {
            Write-Output 'DEGRADED liveness passed; readiness and RPC failed; Gateway is responsive'
        }
        exit 2
    }

    $listener = Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -EQ $Port
    $portArgument = '(?:^|\s)--port(?:=|\s+)"?' + $Port + '"?(?:\s|$)'
    $existing = @(Get-CimInstance Win32_Process -Filter "Name='node.exe'" | Where-Object {
        $_.CommandLine -match '\bgateway\b' -and $_.CommandLine -match $portArgument
    })
    if ($listener) {
        $owners = @($listener.OwningProcess | Sort-Object -Unique)
        $existing = @($existing | Where-Object { $owners.Count -eq 1 -and $_.ProcessId -eq $owners[0] })
        if ($existing.Count -ne 1) {
            Clear-Hold
            Write-Output 'DEGRADED listener ownership unclear; holding launch'
            exit 2
        }
    }
    if ($existing) {
        if ($existing.Count -ne 1 -or !$existing[0].CreationDate) {
            Clear-Hold
            Write-Output 'DEGRADED Gateway process identity unclear; holding launch'
            exit 2
        }
        $process = $existing[0]
        $identity = '{0}:{1:o}' -f $process.ProcessId, $process.CreationDate
        $count = 0
        if (Test-Path -LiteralPath $holdCount) {
            try {
                $previousHold = Get-Content -LiteralPath $holdCount -Raw | ConvertFrom-Json
                if ($previousHold.identity -eq $identity) { $count = [int]$previousHold.count }
            } catch { $count = 0 }
        }
        $count++
        @{identity = $identity; count = $count} | ConvertTo-Json -Compress |
            Set-Content -LiteralPath $holdCount -Encoding ascii
        Write-Output "DEGRADED Gateway probes failed; holding launch ($count)"
        if ($count -ge $AlertAfter -and !(Test-Path -LiteralPath $alerted)) {
            $sent = Send-Alert 'stuck' "readiness, liveness and RPC failed for $count checks; port $Port; pid $($process.ProcessId)"
            if ($sent -eq 'sent') {
                Set-Content -LiteralPath $alerted -Value $count -Encoding ascii
            }
            Write-Output "ALERT unresponsive Gateway process for $count checks; notice $sent"
        }
        exit 2
    }
    Clear-Hold

    $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $previous = 0L
    if ((Test-Path -LiteralPath $attempt) -and
        [long]::TryParse((Get-Content -LiteralPath $attempt -Raw).Trim(), [ref]$previous) -and
        ($now - $previous) -lt $BackoffSeconds) {
        Write-Output 'SKIP restart backoff'; exit 0
    }
    if (Test-Path -LiteralPath $marker) { Write-Output 'SKIP maintenance'; exit 0 }
    $launcherFile = (Resolve-Path -LiteralPath $Launcher).Path
    Set-Content -LiteralPath $attempt -Value $now -Encoding ascii
    Start-Process -FilePath 'wscript.exe' -ArgumentList ('"{0}"' -f $launcherFile) -WindowStyle Hidden
    Write-Output 'START requested; readiness and RPC will be checked on the next watchdog invocation'
    exit 0
} finally {
    if ($held) { $lock.ReleaseMutex() }
    $lock.Dispose()
}
