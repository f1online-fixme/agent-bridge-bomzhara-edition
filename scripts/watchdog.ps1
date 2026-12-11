# watchdog: проверка сервера моста, перезапуск при падении
 $root = "C:\my-projects\agent-bridge"
 $pidFile = "$root\logs\bridge.pid"
 $healthUrl = "http://127.0.0.1:8765/api/health"
 $tokenFile = "$root\config\token.secret"
 $token = (Get-Content $tokenFile -Raw -ErrorAction Stop).Trim()
 $log = "$root\logs\watchdog.log"

function Log($msg) {
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg" | Add-Content $log
}

# 1. Проверка health-эндпоинта
 $alive = $false
try {
    $r = Invoke-RestMethod $healthUrl -Headers @{ "X-Bridge-Token" = $token } -TimeoutSec 5
    $alive = $true
} catch { $alive = $false }

if ($alive) { Log "OK"; exit 0 }

# 2. Не отвечает — проверяем PID-процесс
if (Test-Path $pidFile) {
    $oldPid = Get-Content $pidFile -ErrorAction SilentlyContinue
    if ($oldPid) {
        $proc = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
        if ($proc) {
            Log "WARN: процесс PID $oldPid жив, но health не отвечает — kill"
            Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue
            Start-Sleep 2
        }
    }
}

# 3. Запуск сервера
Log "ACTION: запуск сервера"
 $venvPython = "$root\.venv\Scripts\python.exe"
Start-Process -FilePath $venvPython -ArgumentList "-m", "server.main" `
    -WorkingDirectory $root -WindowStyle Hidden
Log "ACTION: сервер запущен"
