param([switch]$ServerOnly)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$url = 'http://127.0.0.1:8765/'
$health = 'http://127.0.0.1:8765/api/state'

function Test-Ledger {
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri $health -TimeoutSec 2
        return $response.StatusCode -eq 200 -and $response.Content.Contains('"runs"')
    } catch { return $false }
}

if (-not (Test-Ledger)) {
    $python = @(
        'D:\Python312\python.exe',
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe"
    ) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $python) {
        $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
        if ($pythonCommand) { $python = $pythonCommand.Source }
    }
    if (-not $python) { throw '找不到 Python 3.11 或更高版本。请安装 Python 后重新打开账本。' }

    $logDir = Join-Path $root 'logs'
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $stdout = Join-Path $logDir 'ledger-server.log'
    $stderr = Join-Path $logDir 'ledger-server-error.log'
    Start-Process -FilePath $python -ArgumentList @('-m', 'roiledger', 'serve') `
        -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr | Out-Null
    $ready = $false
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 300
        if (Test-Ledger) { $ready = $true; break }
    }
    if (-not $ready) {
        if (-not $ServerOnly) { Start-Process (Join-Path $root 'logs\ledger-server-error.log') }
        exit 1
    }
}

if ($ServerOnly) { exit 0 }

# Prefer a dedicated app window; fall back to the default browser if Edge is absent.
$edgeCandidates = @(
    "$env:ProgramFiles(x86)\Microsoft\Edge\Application\msedge.exe",
    "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
    "$env:LOCALAPPDATA\Microsoft\Edge\Application\msedge.exe"
)
$edge = $edgeCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if ($edge) {
    Start-Process -FilePath $edge -ArgumentList @('--app=' + $url, '--no-first-run')
} else {
    Start-Process $url
}
