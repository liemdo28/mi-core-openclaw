param(
    [Parameter(Mandatory = $true)][ValidateRange(1024, 65535)][int]$Port,
    [Parameter(Mandatory = $true)][string]$StateDirectory,
    [Parameter(Mandatory = $true)][string]$Launcher,
    [string]$OpenClawExecutable = 'openclaw',
    [ValidateRange(30, 3600)][int]$BackoffSeconds = 300
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath $StateDirectory).Path
$marker = Join-Path $root 'gateway-maintenance.flag'
$attempt = Join-Path $root 'gateway-watchdog-attempt.txt'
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

function Test-GatewayRpc {
    $previousState = $env:OPENCLAW_STATE_DIR
    $previousConfig = $env:OPENCLAW_CONFIG_PATH
    try {
        $env:OPENCLAW_STATE_DIR = $root
        $env:OPENCLAW_CONFIG_PATH = Join-Path $root 'openclaw.json'
        & $OpenClawExecutable gateway call health --expect-url $wsUrl --timeout 3000 --json *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $env:OPENCLAW_STATE_DIR = $previousState
        $env:OPENCLAW_CONFIG_PATH = $previousConfig
    }
}

try {
    try { $held = $lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $held = $true }
    if (!$held) { Write-Output 'SKIP overlapping watchdog invocation'; exit 0 }
    if (Test-Path -LiteralPath $marker) { Write-Output 'SKIP maintenance'; exit 0 }

    if (Get-GatewayReady) {
        if (Test-GatewayRpc) { Write-Output 'PASS readiness and RPC'; exit 0 }
        Write-Output 'DEGRADED ready endpoint passed but RPC failed'
        exit 2
    }

    $listener = Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -EQ $Port
    $portArgument = '(?:^|\s)--port(?:=|\s+)"?' + $Port + '"?(?:\s|$)'
    $existing = Get-CimInstance Win32_Process -Filter "Name='node.exe'" | Where-Object {
        $_.CommandLine -match '\bgateway\b' -and $_.CommandLine -match $portArgument
    }
    if ($listener) {
        $rpc = if (Test-GatewayRpc) { 'RPC passed' } else { 'RPC failed' }
        Write-Output "DEGRADED readiness failed; $rpc; existing listener, holding launch"
        exit 2
    }
    if ($existing) {
        Write-Output 'DEGRADED existing Gateway process; holding launch'
        exit 2
    }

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
