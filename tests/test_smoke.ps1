# tests/test_smoke.ps1 — приёмка этапа 1 (финал). Сервер должен быть запущен.
param(
    [string]$Base = "http://127.0.0.1:8765",
    [string]$Token = ""
)
# Путь к токену относительно корня проекта — работает при запуске из любой папки.
$root = Split-Path $PSScriptRoot -Parent
if (-not $Token) {
    $tokPath = Join-Path $root "config\token.secret"
    if (Test-Path $tokPath) {
        $Token = (Get-Content $tokPath -Raw).Trim()
    } else {
        Write-Host "WARN: $tokPath не найден, используется пустой токен (ожидаем 403)" -ForegroundColor Yellow
    }
}
 $script:pass = 0; $script:fail = 0

function Invoke-Api([string]$Method, [string]$Path, $Body = $null) {
    $p = @{ Method = $Method; Uri = "$Base$Path"
            Headers = @{ "X-Bridge-Token" = $Token }; ErrorAction = "Stop" }
    if ($null -ne $Body) { $p.ContentType = "application/json"
                           $p.Body = $Body | ConvertTo-Json -Depth 5 }
    try { return @{ ok = $true; data = (Invoke-RestMethod @p); status = 200 } }
    catch { return @{ ok = $false; status = $_.Exception.Response.StatusCode.value__; data = $null } }
}
function Assert([string]$Name, [bool]$Cond, $Detail = $null) {
    if ($Cond) { $script:pass++; Write-Host "  [OK]   $Name" -ForegroundColor Green }
    else { $script:fail++; Write-Host "  [FAIL] $Name" -ForegroundColor Red
           if ($Detail) { Write-Host "         $Detail" -ForegroundColor Yellow } }
}
function Start-Exec([string]$Command, [int]$Wait = 0) {
    $resp = Invoke-Api Post "/api/exec" @{ raw = $Command; wait_seconds = $Wait }
    if (-not $resp.ok) { throw "Start-Exec HTTP $($resp.status) — терминал занят предыдущим кейсом? Сначала разбери предыдущий FAIL." }
    return $resp.data
}
function Wait-State([string]$Id, [string[]]$States, [int]$TimeoutSec = 60) {
    if ([string]::IsNullOrEmpty($Id)) { return $null }
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    do {
        $resp = Invoke-Api Get "/api/exec/$Id"
        if ($resp.ok -and $resp.data -and $resp.data.state -in $States) { return $resp.data }
        Start-Sleep -Milliseconds 300
    } while ((Get-Date) -lt $deadline)
    return $resp.data
}

Write-Host "== 1. Health =="
 $h = (Invoke-Api Get "/api/health").data
Assert "shell жив"        $h.shell_alive
Assert "ready (init ок)"  $h.ready
Assert "не занят"         (-not $h.busy)

Write-Host "== 2. Экран: dot-source живёт в сессии =="
 $scr = ((Invoke-Api Get "/api/screen?lines=10").data.lines -join "`n")
Assert "промпт BRIDGE> на экране" ($scr -match "BRIDGE>") $scr

Write-Host "== 3. Базовая команда =="
 $r = Start-Exec "Get-ChildItem C:\ | Select-Object -First 15 -ExpandProperty Name" -Wait 30
Assert "DONE" ($r.state -eq "DONE") ($r | ConvertTo-Json -Compress)
Assert "exit 0" ($r.exit_code -eq 0) "rc=$($r.exit_code)"

Write-Host "== 3b. Кодировка UTF-8 (кириллица) =="
 # v0.4.7: раньше проверяли наличие 'Тестовая папка' на C:\ — хрупко (папка
 # могла отсутствовать/переименоваться). Пишем кириллицу напрямую и читаем
 # обратно через мост — проверяем UTF-8 end-to-end, не файловую систему.
 $r = Start-Exec 'Write-Output "Тестовая строка кириллицы"' -Wait 15
Assert "DONE" ($r.state -eq "DONE") "state=$($r.state)"
Assert "exit 0" ($r.exit_code -eq 0) "rc=$($r.exit_code)"
Assert "кириллица читаема" ($r.output_tail -match "Тестовая строка кириллицы") "[$($r.output_tail)]"

Write-Host "== 4. Нативный exit code =="
 $r = Start-Exec "cmd /c exit 7" -Wait 15
Assert "exit_code 7" ($r.exit_code -eq 7) "state=$($r.state) rc=$($r.exit_code)"

Write-Host "== 5. Ошибка cmdlet после native (чистый rc) =="
 $r = Start-Exec "throw 'boom'" -Wait 15
Assert "rc=1, не протухший 7" ($r.exit_code -eq 1) "rc=$($r.exit_code)"

Write-Host "== 6. Чистый хвост: эхо и маркер срезаны =="
 $r = Start-Exec 'Write-Output "one-line"' -Wait 15
Assert "output_tail == 'one-line'" ($r.output_tail.Trim() -eq "one-line") "[$($r.output_tail)]"

Write-Host "== 7. NEEDS_INPUT → /api/type → DONE =="
 $r = Start-Exec '$v = Read-Host "Enter value"; Write-Output "got: $v"'
 $r = Wait-State $r.id @("NEEDS_INPUT","DONE") 15
Assert "NEEDS_INPUT" ($r.state -eq "NEEDS_INPUT") ("state=$($r.state); screen=" + ((Invoke-Api Get "/api/screen?lines=6").data.lines -join " | "))
if ($r.state -eq "NEEDS_INPUT") {
    Assert "подсказка 'Enter value'" ($r.prompt_hint -match "Enter value") $r.prompt_hint
    Invoke-Api Post "/api/type" @{ text = "hello"; submit = $true } | Out-Null
    $r = Wait-State $r.id @("DONE") 15
    Assert "DONE после ввода" ($r.state -eq "DONE") $r.state
    Assert "вывод: got: hello" ($r.output_tail -match "got:\s*hello") $r.output_tail
}

Write-Host "== 8. 409 при занятом терминале =="
 $r = Start-Exec "Start-Sleep 20"
Start-Sleep -Milliseconds 400
 # v0.4.6: /api/exec принимает `raw`, а не `command` — иначе 422, а не 409.
 $c = Invoke-Api Post "/api/exec" @{ raw = "Write-Output x"; wait_seconds = 0 }
Assert "409" ($c.status -eq 409) "status=$($c.status)"

Write-Host "== 9. Interrupt =="
 $busyId = (Invoke-Api Get "/api/health").data.current
Assert "занятая команда видна в health" (-not [string]::IsNullOrEmpty($busyId)) "current=$busyId"
$t0 = Get-Date
Invoke-Api Post "/api/interrupt" | Out-Null
 $r = Wait-State $busyId @("INTERRUPTED") 10
 $elapsed = ((Get-Date) - $t0).TotalSeconds 
Assert "INTERRUPTED быстрее 20с" ($elapsed -lt 15) "elapsed=$elapsed" 
Assert "INTERRUPTED" ($r -and $r.state -eq "INTERRUPTED") "state=$($r.state)"
Start-Sleep -Seconds 1
 $h2 = (Invoke-Api Get "/api/health").data
Assert "свободен" (-not $h2.busy)
 $scr2 = ((Invoke-Api Get "/api/screen?lines=5").data.lines -join "`n")
Assert "промпт вернулся" ($scr2 -match "BRIDGE>") $scr2

Write-Host "== 10. Auth =="
try {
    Invoke-RestMethod "$Base/api/health" -ErrorAction Stop | Out-Null
    Assert "403 без токена" $false "запрос прошёл без токена!"
} catch {
    Assert "403 без токена" ($_.Exception.Response.StatusCode.value__ -eq 403)
}

Write-Host "== 11. Журнал =="
 # v0.4.6: -Tail 200 — за прогон генерируется >40 строк (route/exec_start/exec_end/needs_input),
 # хвоста 40 не хватало, и старые exec_start вытеснялись.
 $logPath = Join-Path $root "logs\journal.jsonl"
 $jl = Get-Content $logPath -Tail 200 | ForEach-Object { $_ | ConvertFrom-Json }
 $s = ($jl | Where-Object event -eq "exec_start").Count
 $e = ($jl | Where-Object event -eq "exec_end").Count
Assert "start/end пары в journal" ($s -ge 7 -and $e -ge 7) "starts=$s ends=$e"

Write-Host ""
Write-Host "ИТОГО: $($script:pass) OK, $($script:fail) FAIL" -ForegroundColor $(if ($script:fail) { "Red" } else { "Green" })
exit ([int]($script:fail -gt 0))