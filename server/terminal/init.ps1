# agent-bridge: инициализация shell-сессии (этап 1)

# 1) PSReadLine выключить ДО всего: его рендерер несовместим с автоматным
#    вводом (bracketed paste склеивает посылки в буферы, дробит эхо, откладывает
#    исполнение). Import перед Remove — чтобы не зависеть от гонки автозагрузки.
try {
    Import-Module PSReadLine -ErrorAction SilentlyContinue
    Remove-Module PSReadLine -Force -ErrorAction SilentlyContinue
} catch {}

# 2) Без ANSI-рендеринга форматирования (таблицы и пр.)
try { $PSStyle.OutputRendering = 'Plain' } catch {}

# 3) UTF-8 везде
[Console]::InputEncoding  = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
 $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
try { chcp 65001 > $null } catch {}

# 4) пейджеры off — тихие убийцы агентного цикла
 $env:PAGER         = 'cat'
 $env:GIT_PAGER     = 'cat'
 $env:SYSTEMD_PAGER = 'cat'
 $env:LESS          = '-FXR'

# 5) прогресс-бары локальных cmdlet — в никуда
$ProgressPreference = 'SilentlyContinue'

function prompt { "BRIDGE> " }

Write-Output "__BRIDGE_READY__"