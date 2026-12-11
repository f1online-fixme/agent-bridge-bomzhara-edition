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

# ---------- выбор Python, независимый от пользователя и старого .venv ----------
# .venv в архиве мог быть создан на другом компьютере/пользователе: в его
# pyvenv.cfg остаётся абсолютный путь к базовому Python. Такой venv нельзя
# использовать, поэтому сначала проверяем, что интерпретатор реально стартует.

function Get-PythonInfo {
    param(
        [string]$Exe,
        [string[]]$Prefix = @()
    )
    if (-not $Exe) { return $null }
    try {
        $version = & $Exe @Prefix -c "import sys; print(str(sys.version_info[0]) + '.' + str(sys.version_info[1]))" 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        $version = [string](@($version) | Select-Object -Last 1)
        if ($version -notmatch '^(\d+)\.(\d+)$') { return $null }
        $major = [int]$Matches[1]
        $minor = [int]$Matches[2]
        if ($major -lt 3 -or ($major -eq 3 -and $minor -lt 10)) { return $null }
        return [pscustomobject]@{
            Exe = $Exe
            Prefix = @($Prefix)
            Version = $version
        }
    } catch {
        return $null
    }
}

function Test-RuntimeDeps {
    param($Info)
    if (-not $Info) { return $false }
    $prefix = @($Info.Prefix)
    try {
        & $Info.Exe @prefix -c "import fastapi, uvicorn, yaml, pyte, winpty" 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

$requirements = Join-Path $root "requirements.txt"
$userVenv = Join-Path $env:LOCALAPPDATA "agent-bridge\venv"
$userVenvPython = Join-Path $userVenv "Scripts\python.exe"

$candidates = @()
$projectVenvPython = Join-Path $root ".venv\Scripts\python.exe"
if (Test-Path $projectVenvPython) {
    $candidates += [pscustomobject]@{ Exe = $projectVenvPython; Prefix = @(); Label = "проектный .venv" }
}
if (Test-Path $userVenvPython) {
    $candidates += [pscustomobject]@{ Exe = $userVenvPython; Prefix = @(); Label = "локальное окружение" }
}

$systemPython = Get-Command python -ErrorAction SilentlyContinue
if ($systemPython) {
    $candidates += [pscustomobject]@{ Exe = $systemPython.Source; Prefix = @(); Label = "python" }
}
$pyLauncher = Get-Command py -ErrorAction SilentlyContinue
if ($pyLauncher) {
    $candidates += [pscustomobject]@{ Exe = $pyLauncher.Source; Prefix = @("-3"); Label = "py -3" }
}

# Python мог быть установлен без добавления в PATH — ищем стандартные места.
$commonPython = @()
$localPythonDir = Join-Path $env:LOCALAPPDATA "Programs\Python"
if (Test-Path $localPythonDir) {
    $commonPython += Get-ChildItem $localPythonDir -Directory -Filter "Python3*" -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending |
        ForEach-Object { Join-Path $_.FullName "python.exe" }
}
foreach ($baseDir in @($env:ProgramFiles, [Environment]::GetFolderPath("ProgramFilesX86"))) {
    if (-not $baseDir -or -not (Test-Path $baseDir)) { continue }
    $commonPython += Get-ChildItem $baseDir -Directory -Filter "Python3*" -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending |
        ForEach-Object { Join-Path $_.FullName "python.exe" }
}
foreach ($path in $commonPython) {
    if (Test-Path $path) {
        $candidates += [pscustomobject]@{ Exe = $path; Prefix = @(); Label = $path }
    }
}

# Убираем дубликаты путей, сохраняя порядок приоритета.
$seen = @{}
$unique = @()
foreach ($c in $candidates) {
    try {
        $key = (Resolve-Path -LiteralPath $c.Exe -ErrorAction Stop).Path.ToLowerInvariant()
    } catch {
        $key = ([string]$c.Exe).ToLowerInvariant()
    }
    if (-not $seen.ContainsKey($key)) {
        $seen[$key] = $true
        $unique += $c
    }
}
$candidates = $unique

$python = $null
$pythonSource = ""
$firstWorking = $null
foreach ($c in $candidates) {
    $info = Get-PythonInfo -Exe $c.Exe -Prefix $c.Prefix
    if (-not $info) {
        if ($c.Label -eq "проектный .venv") {
            Write-Host "[start_srv] проектный .venv не работает у текущего пользователя — пропускаю"
        }
        continue
    }
    if (-not $firstWorking) { $firstWorking = $info }
    if (Test-RuntimeDeps $info) {
        $python = $info
        $pythonSource = $c.Label
        break
    }
}

# Ни один готовый Python не имеет зависимостей — создаём/чиним
# пользовательское окружение в %LOCALAPPDATA% (не трогаем общий .venv).
if (-not $python) {
    if (-not $firstWorking) {
        Write-Host "[start_srv] Python 3.10+ не найден."
        Write-Host "[start_srv] Установите Python с python.org и запустите снова."
        exit 1
    }

    if (Test-Path $userVenvPython) {
        $info = Get-PythonInfo -Exe $userVenvPython
        if (-not $info) {
            Write-Host "[start_srv] локальное окружение повреждено — пересоздаю: $userVenv"
            Remove-Item $userVenv -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    if (-not (Test-Path $userVenvPython)) {
        Write-Host "[start_srv] зависимости не найдены — создаю окружение: $userVenv"
        Write-Host "[start_srv] базовый Python: $($firstWorking.Exe) ($($firstWorking.Version))"
        New-Item -ItemType Directory -Path (Split-Path -Parent $userVenv) -Force | Out-Null
        $prefix = @($firstWorking.Prefix)
        & $firstWorking.Exe @prefix -m venv $userVenv
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $userVenvPython)) {
            Write-Host "[start_srv] не удалось создать venv. Проверьте установку Python."
            exit 1
        }
    }

    Write-Host "[start_srv] устанавливаю зависимости (первый запуск, может занять минуту)..."
    & $userVenvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[start_srv] не удалось обновить pip."
        exit 1
    }
    & $userVenvPython -m pip install -r $requirements
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[start_srv] не удалось установить зависимости из requirements.txt."
        exit 1
    }

    $python = Get-PythonInfo -Exe $userVenvPython
    if (-not (Test-RuntimeDeps $python)) {
        Write-Host "[start_srv] окружение создано, но зависимости не импортируются."
        exit 1
    }
    $pythonSource = "локальное окружение"
}

Write-Host "[start_srv] каталог: $root"
Write-Host "[start_srv] Python: $($python.Exe) ($($python.Version), $pythonSource)"
Write-Host "[start_srv] запуск: $($python.Exe) -m server.main"
Write-Host "[start_srv] панель: $baseUrl"
Write-Host "[start_srv] остановка: Ctrl+C"

$pythonPrefix = @($python.Prefix)
& $python.Exe @pythonPrefix -m server.main
exit $LASTEXITCODE
