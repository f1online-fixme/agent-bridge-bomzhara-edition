<#
.SYNOPSIS
    Установка agent-bridge на Windows (PowerShell 5.1 или 7+).

.DESCRIPTION
    1. Находит Python 3.10+ (py launcher или python в PATH).
    2. Создаёт проектное окружение .venv и ставит requirements.txt.
    3. Создаёт config\hosts.yaml и config\secrets.yaml из *.example.yaml, если их ещё нет.
    4. Проверяет импорт сервера и (по умолчанию) прогоняет тесты.
    5. По желанию добавляет ID расширения в config\app.yaml и запускает сервер.

    Токен моста генерируется сам при первом запуске сервера (config\token.secret).

.PARAMETER SkipTests    Не запускать pytest.
.PARAMETER Recreate     Пересоздать .venv с нуля.
.PARAMETER ExtensionId  ID расширения из chrome://extensions (32 буквы a-p): добавляется в config\app.yaml.
.PARAMETER Start        После установки запустить сервер (start_srv.ps1).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\install.ps1
    .\install.ps1 -ExtensionId abcdefghijklmnopabcdefghijklmnop -Start
#>
[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$Recreate,
    [string]$ExtensionId,
    [switch]$Start
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Write-Step { param([string]$Text) Write-Host "[install] $Text" -ForegroundColor Cyan }
function Write-Warn { param([string]$Text) Write-Host "[install] ВНИМАНИЕ: $Text" -ForegroundColor Yellow }
function Stop-Install { param([string]$Text) Write-Host "[install] ОШИБКА: $Text" -ForegroundColor Red; exit 1 }

if ($env:OS -ne "Windows_NT") {
    Stop-Install "поддерживается только Windows: терминал построен на ConPTY (pywinpty)."
}

# ---------- 1. Python 3.10+ ----------
function Get-PythonVersion {
    param([string]$Exe, [string[]]$PrefixArgs = @())
    try {
        $out = & $Exe @PrefixArgs -c "import sys; print(str(sys.version_info[0]) + '.' + str(sys.version_info[1]))" 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        $text = [string](@($out) | Select-Object -Last 1)
        if ($text -notmatch '^(\d+)\.(\d+)$') { return $null }
        $major = [int]$Matches[1]
        $minor = [int]$Matches[2]
        if ($major -lt 3 -or ($major -eq 3 -and $minor -lt 10)) { return $null }
        return $text
    } catch {
        return $null
    }
}

function Find-Python {
    $candidates = @()
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        foreach ($v in @("-3.13", "-3.12", "-3.11", "-3.10")) {
            $candidates += [pscustomobject]@{ Exe = $py.Source; Args = @($v) }
        }
    }
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($python) { $candidates += [pscustomobject]@{ Exe = $python.Source; Args = @() } }

    foreach ($c in $candidates) {
        $ver = Get-PythonVersion -Exe $c.Exe -PrefixArgs $c.Args
        if ($ver) { return [pscustomobject]@{ Exe = $c.Exe; Args = $c.Args; Version = $ver } }
    }
    return $null
}

$venvDir = Join-Path $root ".venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"

if ($Recreate -and (Test-Path $venvDir)) {
    Write-Step "удаляю старое окружение .venv"
    Remove-Item $venvDir -Recurse -Force
}

# venv из чужого архива указывает на несуществующий базовый Python — такой не годится.
if ((Test-Path $venvPy) -and -not (Get-PythonVersion -Exe $venvPy)) {
    Write-Warn ".venv повреждён или создан на другом компьютере — пересоздаю"
    Remove-Item $venvDir -Recurse -Force
}

if (-not (Test-Path $venvPy)) {
    $found = Find-Python
    if (-not $found) {
        Stop-Install "не найден Python 3.10+. Установите с https://www.python.org/downloads/ (галка Add python.exe to PATH) и запустите скрипт снова."
    }
    Write-Step "создаю .venv на Python $($found.Version)"
    $pyArgs = @($found.Args)
    & $found.Exe @pyArgs -m venv $venvDir
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPy)) { Stop-Install "не удалось создать .venv" }
} else {
    Write-Step ".venv уже есть — использую его"
}

# ---------- 2. Зависимости ----------
Write-Step "обновляю pip и ставлю зависимости (requirements.txt)"
& $venvPy -m pip install --upgrade pip --quiet
if ($LASTEXITCODE -ne 0) { Write-Warn "pip не обновился — продолжаю с имеющейся версией" }
& $venvPy -m pip install -r (Join-Path $root "requirements.txt")
if ($LASTEXITCODE -ne 0) { Stop-Install "pip install завершился с ошибкой (см. вывод выше)" }

# ---------- 3. Конфиги ----------
New-Item -ItemType Directory -Force -Path (Join-Path $root "logs") | Out-Null

foreach ($name in @("hosts", "secrets")) {
    $target = Join-Path $root "config\$name.yaml"
    $example = Join-Path $root "config\$name.example.yaml"
    if (Test-Path $target) {
        Write-Step "config\$name.yaml уже есть — не трогаю"
    } elseif (Test-Path $example) {
        Copy-Item $example $target
        Write-Step "создан config\$name.yaml из примера — отредактируйте под себя"
    } else {
        Write-Warn "нет ни config\$name.yaml, ни config\$name.example.yaml"
    }
}

# ---------- 4. ID расширения ----------
if ($ExtensionId) {
    if ($ExtensionId -notmatch '^[a-p]{32}$') {
        Stop-Install "ExtensionId должен состоять из 32 букв a-p (скопируйте из chrome://extensions)."
    }
    $appYaml = Join-Path $root "config\app.yaml"
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $lines = [System.IO.File]::ReadAllLines($appYaml, $utf8)
    if ($lines -match [regex]::Escape($ExtensionId)) {
        Write-Step "ID расширения уже есть в config\app.yaml"
    } else {
        $out = New-Object System.Collections.Generic.List[string]
        $added = $false
        foreach ($line in $lines) {
            $out.Add($line)
            if (-not $added -and $line -match '^\s*extension_id:\s*$') {
                $out.Add("    - $ExtensionId")
                $added = $true
            }
        }
        if (-not $added) { Stop-Install "в config\app.yaml не найден список extension_id: — добавьте ID вручную." }
        [System.IO.File]::WriteAllLines($appYaml, $out, $utf8)
        Write-Step "ID расширения добавлен в config\app.yaml (нужен перезапуск сервера)"
    }
}

# ---------- 5. Проверки ----------
Write-Step "проверяю импорт сервера"
& $venvPy -c "import server.main" 2>$null
if ($LASTEXITCODE -ne 0) {
    & $venvPy -c "import server.main"
    Stop-Install "сервер не импортируется (см. ошибку выше)"
}

if (-not $SkipTests) {
    Write-Step "запускаю тесты (pytest)"
    & $venvPy -m pytest -q
    if ($LASTEXITCODE -ne 0) { Write-Warn "часть тестов не прошла — запуск возможен, но проверьте вывод выше" }
}

# ---------- Итог ----------
Write-Host ""
Write-Host "Установка завершена." -ForegroundColor Green
Write-Host "Дальше:"
Write-Host "  1. Отредактируйте config\hosts.yaml и config\secrets.yaml (файлы не попадают в git)."
Write-Host "  2. Запустите сервер:   .\start_srv.ps1      панель: http://127.0.0.1:8765/"
Write-Host "  3. Chrome -> chrome://extensions -> Режим разработчика -> Загрузить распакованное -> папка extension\"
Write-Host "  4. Скопируйте ID расширения и выполните:   .\install.ps1 -ExtensionId <ID> -SkipTests"
Write-Host "     затем перезапустите сервер:             .\start_srv.ps1 -Restart"

if ($Start) {
    Write-Step "запускаю сервер"
    & (Join-Path $root "start_srv.ps1")
}
