# start_srv.ps1 — запуск agent-bridge в pwsh
# Использование:
#   .\start_srv.ps1            — запустить, если ещё не запущен
#   .\start_srv.ps1 -Restart   — остановить текущий agent-bridge и запустить заново

param(
    [switch]$Restart
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$port = 8765
$baseUrl = "http://127.0.0.1:$port/"
$pidFile = Join-Path $root "logs\bridge.pid"

function Get-PortOwner {
    $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($conn) { return [int]$conn.OwningProcess }
    return $null
}

function Get-ProcessInfo {
    param([int]$ProcessId)
    Get-CimInstance Win32_Process -Filter "ProcessId=$ProcessId" -ErrorAction SilentlyContinue
}

# Проверяем, не занят ли порт: вторая копия сервера не сможет забиндиться
# и оставит в консоли неинформативную ошибку WinError 10048.
$ownerPid = Get-PortOwner
if ($ownerPid) {
    $proc = Get-ProcessInfo -ProcessId $ownerPid
    $procName = if ($proc) { $proc.Name } else { "unknown" }
    $cmdLine = if ($proc) { [string]$proc.CommandLine } else { "" }
    $isBridge = $cmdLine -match "server\.main"

    if (-not $Restart) {
        Write-Host "[start_srv] порт $port уже занят: PID $ownerPid ($procName)"
        if ($isBridge) {
            Write-Host "[start_srv] agent-bridge уже запущен: $baseUrl"
            Write-Host "[start_srv] перезапустить: .\start_srv.exe -Restart"
            exit 0
        }
        Write-Host "[start_srv] это не agent-bridge. Командная строка: $cmdLine"
        exit 1
    }

    if (-not $isBridge) {
        Write-Host "[start_srv] отказ: порт $port занят посторонним процессом PID $ownerPid."
        Write-Host "[start_srv] -Restart останавливает только agent-bridge (python -m server.main)."
        exit 1
    }

    Write-Host "[start_srv] останавливаю agent-bridge PID $ownerPid..."
    Stop-Process -Id $ownerPid -Force

    for ($i = 0; $i -lt 50; $i++) {
        if (-not (Get-PortOwner)) { break }
        Start-Sleep -Milliseconds 100
    }
    if (Get-PortOwner) {
        Write-Host "[start_srv] не удалось освободить порт $port."
        exit 1
    }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
}

# init.ps1 не подписан, а политика RemoteSigned его блокирует.
# Меняем политику только для этого процесса, системные настройки не трогаем.
$env:PSExecutionPolicyPreference = "Bypass"
$env:PYTHONIOENCODING = "utf-8"

$venvPython = Join-Path $root ".venv\Scripts\python.exe"
if (Test-Path $venvPython) {
    $python = $venvPython
} else {
    $python = "python"
}

Write-Host "[start_srv] каталог: $root"
Write-Host "[start_srv] запуск: $python -m server.main"
Write-Host "[start_srv] панель: $baseUrl"
Write-Host "[start_srv] остановка: Ctrl+C"

& $python -m server.main
exit $LASTEXITCODE
