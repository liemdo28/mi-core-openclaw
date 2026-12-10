param(
    [Parameter(Mandatory)] [string] $ModelsDirectory,
    [string] $OllamaPath = (Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'),
    [ValidateRange(1024, 65535)] [int] $Port = 11435
)

$ErrorActionPreference = 'Stop'
$ollama = (Resolve-Path -LiteralPath $OllamaPath).Path
$models = (Resolve-Path -LiteralPath $ModelsDirectory).Path
if (-not (Test-Path -LiteralPath $ollama -PathType Leaf) -or -not (Test-Path -LiteralPath $models -PathType Container)) {
    throw 'OpenClaw Ollama executable or model store is missing.'
}

$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    if (@($listener | Where-Object LocalAddress -ne '127.0.0.1').Count -gt 0) {
        throw 'An existing listener is not bound exclusively to IPv4 loopback.'
    }
    $installed = Get-Process -Id ($listener | Select-Object -ExpandProperty OwningProcess -Unique) -ErrorAction Stop
    if (@($installed | Where-Object { $_.Path -ne $ollama }).Count -gt 0) {
        throw 'OpenClaw Ollama port is in use by another executable.'
    }
    return
}

$env:OLLAMA_HOST = "127.0.0.1:$Port"
$env:OLLAMA_MODELS = $models
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_CONTEXT_LENGTH = '8192'
$env:OLLAMA_NUM_PARALLEL = '1'
$env:OLLAMA_MAX_LOADED_MODELS = '1'
Start-Process -FilePath $ollama -ArgumentList 'serve' -WindowStyle Hidden
