# agent-bridge — architecture snapshot

doc_version: 1.0 (после этапа 5.4 + сценарий разведки дисков)
Формат: живой документ, обновляется через @file-цикл при значимых изменениях.

## 1. Назначение

Мост «LLM-чат → локальный терминал → VPS», модель-агностичный: любой
веб-чат (сейчас chat.z.ai) управляет Windows-хостом и пулом VPS через
контролируемый канал: политики исполнения, пины на мутации, полный
аудит, push-обратная связь.

Роли: LLM — исполнитель с прямым каналом; оператор — супервизор
(пины на мутации, перезапуск сервера, STOP в один клик).

## 2. Структура проекта

server/
  main.py          FastAPI: /api/* + /ext/* + EventBus + AllQueue + SSE-терминал
  config.py        app.yaml + load_yaml
  terminal/
    session.py     ConPTY (pywinpty): spawn без аргументов, init-инъекция с ретраями,
                   OutputCapture (истина для логики), pyte-экран (для глаз)
    vt.py          OutputCapture (append-only, since_pair атомарно, strip_ansi),
                   ScreenView, часы тишины по видимому тексту
    wrapper.py     обёртка v3: ОДНА строка, Invoke-Expression, LASTEXITCODE=null,
                   EAP=Stop (non-terminating ошибки дают rc=1), nonce-маркер
    marker.py      find_marker (строгое начало строки), guess_prompt (confirm/
                   password/pager/free_text), clean_output (префикс-проход эха)
    init.ps1       UTF-8, PAGER=cat, PSReadLine OFF, prompt BRIDGE, READY-маркер
  router/
    targets.py     hosts.yaml + встроенная local, селекторы @alias/@all/@all:tag,
                   quote-rewrite ssh (команда как данные)
    validate.py    структурная валидация: одна строка, длина, control-chars,
                   bare-exit, вечные команды, редирект-бамп
    policy.py      дефолтные тир-паттерны (default-deny fallback), матрица
                   scope x tier -> action, tag_overlays, CircuitBreaker
    secrets.py     алиасы: resolve в момент исполнения, mask в журналах
    pipeline.py    raw -> Plan (targets, rewritten, tier, action, issues)
  state/
    runner.py      ExecRunner: одна активная команда, watcher (маркер/тишина/
                   NEEDS_INPUT/таймауты), чистка вывода
    store.py       ApprovalStore: карточки kind=cmd|file|all, пин 4 цифры
    journal.py     journal.jsonl append-only аудит
  ui/static/       панель: index.html, app.js v13, style.css, vendor/xterm
extension/         MV3 0.4.0, permissions: storage
  content.js v6    извлечение блоков (code без codespan + строковый fallback
                   с гардом против декораторов), dispatch cmd/file,
                   pollEvents /ext/events (Last-Event-ID, дедуп), heartbeat 20с
  background.js    прокси sendMessage -> fetch (без CORS), getToken
  popup            токен, Apply/OK (EN, utf-8)
  offscreen        удалён — push живёт в content

config/
  app.yaml         порт 8765, token, pty размеры, tail_lines, таймауты
  hosts.yaml       цели (вне git)
  policies.yaml    скоуп-матрицы, prod-оверлей
  secrets.yaml     алиасы секретов (вне git)
bootstrap/contract.md   контракт для LLM
tests/             42 юнит + smoke.ps1
docs/architecture.md   этот файл
logs/              journal.jsonl, backups/

## 3. Компоненты и жизненные циклы

БРАУЗЕР:
  [chat.z.ai] content v6: extract -> SW -> /ext/exec|/ext/file;
              pollEvents (/ext/events SSE) -> handleEvent -> fillChatInput;
              heartbeat 20с
  [панель]    app.js v13: pollState 1с (бейджи, карточки, фокус-протекция
              сигнатурой), xterm.js <- /api/term SSE, форма/буфер/STOP
МОСТ (uvicorn 127.0.0.1:8765):
  lifespan: config -> resolve_shell (probe, фильтр WindowsApps) ->
            TerminalSession (wait_ready с ретраями) -> vault/policy/
            registry/AllQueue/EventBus -> runner
  ExecRunner: одна активная команда (busy -> 409); watcher каждые 150мс:
              маркер -> DONE | cancel -> INTERRUPTED | hard -> TIMEOUT |
              тишина+приглашение -> NEEDS_INPUT
  EventBus:   outbox 500, id-нумерация; подписчики SSE c Last-Event-ID
  CB:         10 auto подряд / 60 в час; участие человека сбрасывает
ХОСТ: pwsh-сессия: нативные команды, wsl -- (без пайпов внутри),
      ssh к VPS (quote-rewrite, ключи)
VPS:  Ubuntu xN, доступ по ключам; снапшоты перед мутациями

## 4. Потоки запрос-ответ

4.1 Команда из чата (auto):
  блок с @local cmd -> content (2 тика стабильности, hash-дедуп) ->
  SW POST /ext/exec -> plan (read_only, auto) -> vault.resolve ->
  runner (обёртка+nonce) -> pwsh IEX -> маркер rc -> clean_output ->
  reply_text -> fillChatInput -> оператор Enter -> LLM видит вывод

4.2 Мутация из чата:
  action=confirm_id -> reply с пином -> оператор: панель, пин ->
  /api/approve -> _execute -> publish(exec_done) -> SSE -> content ->
  fillChatInput «исполнено» -> LLM видит сам, без сообщений оператора

4.3 Файл из чата:
  блок @file путь+контент -> оператор копирует -> панель «Из буфера» ->
  parse -> /api/file (sha256, бэкап при перезаписи) -> пин -> запись ->
  publish(file_done) -> push в чат

4.4 Ручной ввод/интерактив:
  печать в xterm -> буфер 25мс -> /api/type -> ConPTY; Read-Host/пароли/
  y-n -> NEEDS_INPUT эвристика -> подсказка; ответ возможен и прямо
  в видимом терминале

4.5 Аварийный контур:
  STOP -> interrupt (Ctrl+C) + approvals.clear + paused + publish(killed)
  -> новые исполнения дают 429 -> resume продолжает
  CircuitBreaker: порог -> 429 -> участие человека сбрасывает серию

## 5. Инварианты безопасности

1. Команда LLM исполняется только после pipeline.plan; default-deny:
   нераспознанное не может быть auto
2. Маркер завершения: nonce на команду, генерируется локально, печатается
   локальной обёрткой, наружу не уходит; в отчётах маскируется
3. Обёртка v3 = одна строка (очередь консольного ввода съедает маркер
   интерактивными командами — урок этапа 1)
4. Секреты: только алиасы в текстах; resolve в момент исполнения; mask
   на всех выходах; значения без кавычек и спецсимволов
5. ssh-rewrite: команда как данные в одинарных кавычках, внутренние
   одинарные удваиваются — вырваться из контейнера нельзя
6. wsl -- без пайпов внутри (EOF-зависание grep в ConPTY); фильтрация
   на стороне PowerShell
7. StaticFiles mount — последний маршрут в main.py (тест следит)
8. ps1-файлы — UTF-8 с BOM; после правок manifest.json — сверять
   permissions (потеря storage дала пять симптомов сразу)
9. /ext/*: токен + Origin chrome-extension; POST через SW (без CORS),
   из content только GET /ext/events (CORS allowlist на домен чата)
10. Мутации Windows/реестра/сетей — confirm_id + снапшоты (ledger,
    этап 6); ufw enable — только после allow ssh

## 6. База знаний окружения (эмпирика)

- Z.ai рендерит код через CodeMirror (cm-*), элементы code непостоянны:
  работают только семантические признаки (@-строки) и структурные якоря
  (.chat-assistant, #chat-input)
- Рендерер выедает fenced-бэктики из innerText — парсинг фенсов запрещён
- Thought Process входит в innerText .chat-assistant — при стриме
  сообщения склеиваются; считаем два тика стабильности
- pywinpty: spawn без argv (нестабильно), init — инъекция с ретраями
- PSReadLine в сессии моста выключать (bracketed paste ломает ввод)
- ConPTY: Enter = CR; UTF-8 через init.ps1 и chcp 65001
- pwsh из Program Files WindowsApps не исполним напрямую (ACL MSIX) —
  только шим или MSI-путь
- wsl -l -v выдаёт UTF-16LE; холодный старт wsl > 20 секунд
- wsl -- без пайпов: bash -c с grep висит без EOF в ConPTY
- pytest: basetemp вне системного Temp (ACL), cacheprovider выключен
- Chrome MV3: offscreen в данном окружении не работает — push в content

## 7. Дорожная карта

Выполнено:
  Этап 1: ConPTY-ядро (обёртка v3, маркеры, NEEDS_INPUT)
  Этап 2: роутер (цели/теги, default-deny, оверлеи, секреты)
  Этап 3: панель (терминал, карточки, CB, kill, @file)
  Этап 4: адаптер chat.z.ai (циклы auto/confirm)
  Этап 5: push-канал, self-edit, @all-очередь, инвентаризация версий

Дальше:
  Этап 6 (боевой): ssh-ключи vps1; сессия UFW (снапшот, allow ssh,
  enable); 3x-ui (NEEDS_INPUT установщик); ssh-доставка @file
  Этап 7: ledger снапшотов с rollback; адаптеры других чатов (Qwen
  следующий); heartbeat-бейджи всех адаптеров; дедуп-баг тройного
  исполнения (расследовать msg_hash); однострочный @file в fallback