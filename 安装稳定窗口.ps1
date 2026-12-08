$ErrorActionPreference = 'Stop'
$sourceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$installRoot = Join-Path $env:LOCALAPPDATA 'Programs\AI 协作 ROI 账本'
New-Item -ItemType Directory -Force -Path $installRoot | Out-Null
$preserveData = Test-Path -LiteralPath (Join-Path $installRoot 'data')
$preserveConfig = $false
$installedConfig = Join-Path $installRoot 'config.json'
if (Test-Path -LiteralPath $installedConfig) {
    try { $preserveConfig = (Get-Content -LiteralPath $installedConfig -Raw | ConvertFrom-Json).hourly_value_source -eq '用户设置' } catch {}
}
$entries = Get-ChildItem -LiteralPath $sourceRoot -Force | Where-Object {
    $_.Name -notin @('.git', '.venv', '__pycache__', 'logs', '.codex') -and
    -not ($_.Name -eq 'data' -and $preserveData) -and
    -not ($_.Name -eq 'config.json' -and $preserveConfig)
}
foreach ($entry in $entries) { Copy-Item -LiteralPath $entry.FullName -Destination $installRoot -Recurse -Force }
$root = $installRoot
$launcher = Join-Path $root '启动账本窗口.ps1'
$powerShell = Join-Path $PSHOME 'powershell.exe'
$pythonCandidates = @('D:\Python312\python.exe', "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe")
$python = $pythonCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $python) { $command = Get-Command python.exe -ErrorAction SilentlyContinue; if ($command) { $python = $command.Source } }
if (-not $python) { throw '需要 Python 3.11 或更高版本；安装后再运行本脚本。' }

$desktop = [Environment]::GetFolderPath('Desktop')
$shortcutPath = Join-Path $desktop 'AI 协作 ROI 账本.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $powerShell
$shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$launcher`""
$shortcut.WorkingDirectory = $root
$shortcut.Description = '打开本机 AI 协作 ROI 账本'
$shortcut.Save()

$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$serverCommand = "`"$powerShell`" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$launcher`" -ServerOnly"
try {
    New-Item -Path $runKey -Force | Out-Null
    Set-ItemProperty -Path $runKey -Name 'AICollaborationROILedger' -Value $serverCommand
} catch {
    # Some managed Windows profiles block Run-key writes; use the per-user
    # Startup folder shortcut instead (no administrator rights required).
    $startup = [Environment]::GetFolderPath('Startup')
    $startupShortcut = $shell.CreateShortcut((Join-Path $startup 'AI 协作 ROI 账本服务.lnk'))
    $startupShortcut.TargetPath = $powerShell
    $startupShortcut.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$launcher`" -ServerOnly"
    $startupShortcut.WorkingDirectory = $root
    $startupShortcut.Save()
}

# Start it now so the desktop shortcut is immediately usable.
& $powerShell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File $launcher -ServerOnly
Write-Host "已安装到：$installRoot"
Write-Host "已配置：桌面快捷方式 $shortcutPath；登录 Windows 后自动启动本地账本服务。"
Write-Host '现在双击桌面的“AI 协作 ROI 账本”即可打开独立窗口；源代码目录可关闭或移动。'
