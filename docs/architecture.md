# agent-bridge — architecture

doc_version: 2.4 (WinRM/RouterOS wrappers, $ in secrets, 5 adapters, jobs, auto-fit PTY)

## 1. Назначение и роли

Мост «LLM-чат → локальный сервер → терминалы»: модель-агностичное
управление Windows-хостом, роутерами OpenWrt/MikroTik и VPS-парком через
веб-чат. Политики исполнения (default-deny, тир-матрицы), пины на
мутации, полный аудит (journal), push-обратная связь, self-edit (LLM
правит код проекта через тот же канал).

**Роли:**
- **LLM** — исполнитель с прямым каналом; генерирует команды в код-блоках.
- **Оператор** — супервизор (пины, перезапуск сервера, STOP, финальные решения).
- **Мост** — FastAPI-сервер, удерживающий ConPTY-сессию pwsh, исполняющий команды и публикующий результаты.

**Три режима доверия:** обычный → SOFT bypass → FULL bypass+prod.

---

## 2. Схема работы
┌─ БРАУЗЕР ─────────────────────────────────────────────────────────┐
│ 																	│
│ [Вкладка chat] [Вкладка панели 127.0.0.1] 						│
│ content.js (v17.3): app.js (pollState 1 сек): 					│
│ • извлечение @-команд/@file • очередь карточек, пины 				│
│ • POST через background SW • xterm.js ← SSE /api/term 			│
│ • SW-поллер событий • кнопки: STOP/resume/буфер 					│
│ • fillChatInput (ответы) • бейджи (shell/статистика) 				│
│		  │ 							   │						│
│ 		  │ fetch POST /ext/*			   │ fetch /api/*			│
│		  │ (SW = прокси, нет CORS)		   │ (same-origin)			│
└─────────┼────────────────────────────────┼────────────────────────┘
		  ▼ 							   ▼
┌─ МОСТ: python -m server.main (uvicorn, 127.0.0.1:8765) ───────────┐
│																    │
│ main.py (транспорт):												│
│ /api/exec → Pipeline.plan → tier/action → исполнение|карточка 	│
│ /api/approve(пин) → AllQueue(@all) | execute() → runner 			│
│ /api/file → карточка файла (sha256, бэкап) → пин → запись 		│
│ /ext/* → то же + origin:chrome-extension:// + дедуп hash 			│
│ /ext/events_since → EventBus (SW-поллинг) 						│
│ /api/term → OutputCapture.raw ──(SSE)──► xterm.js 				│
│ /api/term/resize ← cols/rows auto-fit → ConPTY.setwinsize+pyte 	│
│ /api/state ←← единый слепок для панели (health/pending/...) 		│
│ 																	│
│ runtime.py (состояние и сервисы): 								│
│ ctx (RuntimeCtx) — единая точка правды (session, runner, bus...)	│
│ EventBus (capacity 10000) ApprovalStore (пины 2 цифры) 			│
│ History (JSONL) SessionStats (информер) 							│
│ handle_jobs (wait/status/type/kill) 								│
│ 																	│
│ ExecRunner ──► ConPTY (pwsh + init.ps1) ──► OutputCapture 		│
│ │ pwsh: wsl -- / ssh / winrm / curl / PS-cmd 						│
│ └─ watcher: маркер RDY<nonce><rc>__, тишина, NEEDS_INPUT 			│
└────────────┬──────────────────────────────────────────────────────┘
			 ▼ (ssh/winrm/curl из pwsh-сессии, quote-rewrite в targets.yaml)
[VPS Ubuntu ×N] / [WinRM-хосты] / [MikroTik RouterOS] / [Local]

---

## 3. Структура проекта

agent-bridge/
├── server/
│		├── main.py # FastAPI: роуты, lifespan, mount
│		├── runtime.py # ctx, EventBus, BypassState, History,
│		│ # AllQueue, handle_jobs, execute
│		├── config.py # app.yaml + load_yaml
│		├── terminal/
│		│		├── session.py # ConPTY (pywinpty), OutputCapture, wait_ready
│		│		├── vt.py # OutputCapture (истина) + pyte (экран)
│		│		├── wrapper.py # обёртка v3: IEX-однострочник, nonce
│		│		├── marker.py # _RDY..., guess_prompt, clean_output
│		│		└── init.ps1 # UTF-8, пейджеры off, prompt BRIDGE>
│		├── router/
│		│		├── targets.py # hosts.yaml, @alias/@all, rewrite (ssh/winrm/routeros)
│		│		├── validate.py # валидация (multiline, exit, TUI, redirect)
│		│		├── policy.py # tier-классификатор, матрицы, overlays
│		│		├── secrets.py # {{alias}}: resolve + mask
│		│		└── pipeline.py # фасад: raw → plan (target×rewrite×tier)
│		├── state/
│		│		├── runner.py # EXEC-наблюдатель: маркер, NEEDS_INPUT
│		│		├── store.py # ApprovalStore: карточки, пин-коды
│		│		└── journal.py # journal.jsonl — полный аудит
│		└── ui/static/ # веб панель (app.js, index.html, style.css)
├── extension/ # MV3: content v17.3, background, popup
├── config/
│		├── app.yaml # порты, pty, токен, таймауты
│		├── hosts.yaml # ЦЕЛИ (ssh/winrm/routeros), теги, секреты
│		├── policies.yaml # матрицы скоупов, overlay тегов
│		└── secrets.yaml # {{alias}} (gitignore)
├── docs/
│		└── architecture.md # этот файл
├── bootstrap/
│		└── contract.md # правила для LLM
├── tests/ # 73 unit-теста + smoke.ps1
└── logs/ # journal.jsonl, history.jsonl, backups/, bridge.pid

---

## 4. Классификатор команд и безопасность

### 4.1 Уровни (tiers) и действия (actions)

| Tier			| Описание			  | Пример							 |
|---------------|---------------------|----------------------------------|
| `read_only`	| Ничего не меняет	  | `ls`, `Get-Date`, `ufw status`	 |
| `reversible`	| Меняет, но обратимо | `touch`, `cp`, `New-Item`		 |
| `system`		| Системные настройки | `sudo`, `reg add`, `Set-Service` |
| `destructive` | Необратимо		  | `rm -rf`, `dd`, `mkfs`			 |

Actions: `auto` (без подтверждения), `confirm` (кнопка), `confirm_id` (пин).

### 4.2 Матрица и оверлеи
Маппинг `tier → action` зависит от скоупа (`vps`, `windows-local`, `files`) и тегов цели (`prod` повышает строгость). Неопознанная команда → fallback `reversible` (default-deny).

### 4.3 Композитные команды
Разбиваются по `;`, `|`, `&`, `&&` (вне кавычек) → классифицируется каждый сегмент → итоговый tier = строжайший.

### 4.4 Защёлки в pipeline
- `>` вне кавычек (кроме `2>&1`, `>&2`) поднимает `read_only` до `reversible` (`2> file`, `&> file` — тоже запись).
- `ssh`/`scp` на `@local` дают безусловный `confirm_id`.

### 4.5 Инварианты безопасности (v0.5.1)
1. default-deny: нераспознанное не может быть auto;
2. nonce-маркеры per-command, локальная генерация/печать, маскирование наружу;
3. обёртка v3 = одна строка (очередь ввода съедает маркеры);
4. секреты: только `{{alias}}`, resolve при исполнении, mask всюду (все непустые секреты маскируются, независимо от длины);
5. ssh-rewrite: команда как данные (одинарные удваиваются); `BatchMode/-T/ServerAlive` — против висяков;
6. `wsl --` без пайпов внутри; фильтрация на PS-стороне;
7. `mount('/')` — последний маршрут (тест следит);
8. `/ext/*`: токен + Origin `chrome-extension://`; из content — только GET;
9. события EventBus: capacity 10000; при отставании клиента `events_len` в health помогает ресинхронизироваться;
10. @-цели и @-команды в тексте LLM-сообщений **запрещены** вне код-блоков (трёхуровневая защита: content-гард + decorative-валидатор + контракт);
11. `/api/boot` — same-origin (`Origin`, либо `Sec-Fetch-Site: same-origin`/`Referer` для GET без `Origin`) или расширение с точным `Origin`/`X-Bridge-Extension-Id`;
12. автономные циклы (BYPASS full) — без `alert/confirm/prompt`;
13. оператор — единственный арбитр остановки (STOP/пины);
14. WinRM: `New-PSSession -Credential` (пароль не попадает в список процессов);
15. Валидация секретов разрешает `$` (для паролей Windows), но запрещает кавычки и `\`.

---

## 5. Адаптеры LLM-чатов (5 каналов)

`content.js` (v17.3): таблица `ADAPTERS` по `hostname`. Popup-переключатели:
выключенный адаптер — content не активен на своём домене. После правки
селекторов требуются перезагрузка расширения (`chrome://extensions` ⟳) и
**F5** на вкладке чата.

| Домен				| lastMsg										 | Код-блоки									 | Input						  | Авто-отправка				|
|-------------------|------------------------------------------------|-----------------------------------------------|--------------------------------|-----------------------------|
|`chat.z.ai`		|`.chat-assistant`								 |`.cm-content .cm-line` + `code:not(.codespan)` |`#chat-input`					  |keydown Enter (Stop→Send)	|
|`chatgpt.com`		|`[data-message-author-role="assistant"]`		 |`.cm-content` / `pre code`					 |`#prompt-textarea`			  |кнопка send / insertParagraph|
|`chat.qwen.ai`	  	|`.qwen-chat-message-assistant`					 |`.monaco-editor .view-line` + NBSP-норм.		 |`textarea[class*=message-input]`|keydown Enter				|
|`gemini.google.com`|`model-response, response-container`		 	 |`[data-test-id="code-content"]` / `code-block` |`.ql-editor`					  |keydown Enter				|
|`chat.deepseek.com`|`.ds-markdown.ds-assistant-message-main-content`|`pre`											 |`textarea#chat-input`			  |keydown Enter				|

**Правила извлечения:**
- команда начинается с `@цель+пробел`; гард от `@name(...)` (декораторы);
- NBSP-нормализация (U+00A0 → пробел) для Monaco;
- декоративные символы (стрелки/эмодзи) вне кавычек — отсекаются (гард `hasDecorativeOutsideQuotes`);
- хвосты-пояснения после `;` — отсекаются;
- `@file`-блоки из чата не доставляются (канал: буфер → панель);
- дедуп `recentCmds` (30с), **кроме** `jobs`-команд — их повтор нормален;
- для `jobs`-команд не применяется и гард `lastHash`: новое DOM-сообщение
  с тем же `jobs wait cmd_...` — это новый запрос; от повторной отправки
  того же сообщения каждые 700 мс защищает `sameMsg`;
- generation-gate: пока в композере видна кнопка Stop (`div[aria-label="Stop"]`,
  fallback `button.rounded-full span.size-3.rounded-xs`), команда не отправляется;
- стабилизация `stableTicks×2` + 2.5 с тишины после смены Stop → Send
  (не отправлять во время стрима и на паузах генерации);
- push-фильтр: событие с `adapter` доставляется только своему адаптеру.

**background.js:** прокси `sendMessage→fetch` (обход CORS), `getToken`,
`getBypassState`, heartbeat-релей, кнопка `grabLast`, SW-поллер событий
с пер-вкладочными курсорами (`tabCursors`).

**popup:** токен, Apply/OK, 5 чекбоксов адаптеров (`ad_zai`…`ad_deepseek`),
статус сервера, **кнопка «📥 Подхватить команду»** (`grabLast`) —
принудительный подхват последней команды из активной вкладки без F5.

---

## 6. Длительные команды и `jobs`

Если команда не завершилась за `wait_seconds` (60 с в `/ext/exec`),
мост возвращает `⏳ RUNNING` или `⏸ NEEDS_INPUT` и `exec_id`. Управление:

| Команда						| Действие								 |
|-------------------------------|----------------------------------------|
|`@local jobs status <id>`		|Мгновенный статус + tail				 |
|`@local jobs wait <id> [sec]`  |Ждать до 60 с							 |
|`@local jobs type <id> <текст>`|Интерактивный ввод (только для активной)|
|`@local jobs kill <id>`		|Ctrl+C + добивание детей через 2 с		 |

При завершении `handle_jobs` публикует `exec_done` (с дедупом по
`ctx.exec_done_published`), гарантируя доставку финала в композер даже
если синхронный ответ `dispatchCmd` потерялся.

---

## 7. Режимы BYPASS

**SOFT:** все тир-барьеры сняты, кроме `destructive` и `prod`-целей.
Для них создаётся карточка **без пина** (только кнопка «Выполнить»).
`prod_ok` в этом режиме всегда `false`.

**FULL:** полная автономия — карточки не создаются вообще.
Результаты автоматически отправляются в ленту через 20 с
(`maybeAutoSend`). Если `prod_ok=true` — включаются и `prod`-цели.

**Включение/выключение:** панель ⚡ BYPASS → модалка (уровень, prod-галка,
3 кнопки: Отмена / Включить / Выключить). Выключение также через
⛔ STOP.

---

## 8. Потоки запрос → ответ

**8.1 Команда из чата (auto):**
LLM → блок → content (стабилизация, дедуп) → SW `POST /ext/exec` →
`pipeline.plan` → `execute()` → runner → маркер → reply → `fillInput`.
Пуш не нужен — ответ синхронный.

**8.2 Мутация из чата:**
`plan` → `confirm_id` → карточка (`meta.adapter` = отправитель) →
`reply` с пином → оператор: панель, пин → `execute()` →
`publish(exec_done, adapter=...)` → SW-поллер → content → `fillInput`.

**8.3 Файл:**
блок → буфер → панель «📋 Из буфера» → `/api/file` (sha256, бэкап) →
пин → запись → `publish(file_done)` → push в чат.

**8.4 Дедуп ext-команд:**
ключ `(msg_hash, окно 90с)`. То же сообщение в окне = дубль;
позже = осознанный повтор. Content при `duplicate` — retry с
пересолом hash (до 3 раз).

**8.5 Ручной ввод:**
печать в xterm → буфер 25 мс → `/api/type` → ConPTY.
Интерактивные сессии — ручной режим, мост — только транспорт.

**8.5.1 Auto-fit терминала:**
`fitTerminal()` измеряет `.xterm-viewport` и размер ячейки, считает
`cols/rows`, вызывает `term.resize()` и `POST /api/term/resize`.
Сервер применяет размер к реальному PTY (`setwinsize`) и к pyte
(`Screen.resize`). `/api/state` отдаёт фактический размер сессии, а не
значение из `config/app.yaml`. Пересчёт — при старте, `ResizeObserver`
и `window.resize` (debounce 120 мс); при расхождении с сервером панель
считает локальный fit источником истины и повторно синхронизирует PTY.

**8.6 Аварийный контур:**
⛔ STOP → `paused=true` + `interrupt()` + `approvals.clear()` +
`bypass.off()` + `publish(killed)` → 429 на всё новое → ▶ resume.
При `paused` панель блокирует ввод в терминал, а `/api/type`, `/api/edit`
и `/api/bypass/on` отвечают 429; `AllQueue` проверяет паузу перед каждой
целью серии.

---

## 9. Обертки целей (карты обслуживаемых хостов)

Тип цели задаётся в `config/hosts.yaml` (поле `type`). Если у цели есть пароль (WinRM/RouterOS), в `hosts.yaml` указывается имя алиаса (`password: p_win`), а сам пароль — в `config/secrets.yaml` (`p_win: "Pa$$w0rd"`).

### SSH (Linux, OpenWrt)
`type: ssh`, `host`, `user`, `port`, опционально `identity`, `tty`.
`rewrite` строит `ssh ... 'команда'` с `BatchMode=yes`, `-T`, `ServerAliveInterval=10`.

### PowerShell (local)
`type: powershell` — без обёртки, исполняется в текущей ConPTY-сессии.

### WinRM (Windows-хосты)
`type: winrm`, `host`, `user`, `port` (по умолчанию 5985), `password`.
**Реализация (v0.5.0):** per-command `New-PSSession` + `Invoke-Command -Session`.
Команда для выполнения кодируется в **Base64 (UTF-16LE)**, чтобы избежать проблем с кавычками и экранированием.
Пароль передаётся через `PSCredential` (не светится в списке процессов ОС).
Сессия закрывается в `finally` блоке. Вывод очищается от CLIXML.

### RouterOS (MikroTik) — REST API
`type: routeros`, `host`, `user` (по умолчанию admin), `port` (по умолчанию 443), `password`.
**Реализация (v0.5.0):** Обертка автоматически строит `curl -sk -u 'user:{{password}}' https://host/rest/<путь>`.
В чате нужно писать только REST-путь (например, `/interface` или `-X PATCH -d '{"disabled":"true"}' /interface/ether1`).
Правило: `www`/`www-ssl` только LAN. Мутации (PATCH/PUT/POST/DELETE) — `system` tier, всегда пин.

---

## 10. База знаний окружения (эмпирика)

**Z.ai:** CodeMirror, `.cm-content` / `.cm-line` (одна строка на блок,
рендер непостоянен). Внутри `.chat-assistant` есть Thought Process.
Стрелка `→` в формат-строке PowerShell — данные, не декор (фикс v17).
Во время ответа в композере вместо `#send-message-button` показывается
`div[aria-label="Stop"]` (внутри — `button ... span.size-3.rounded-xs`).
Это единственный надёжный признак окончания стрима; без него паузы
генерации >1.4 с давали обрезанную команду (регрессия v18.x, фикс v18.4).
**ChatGPT:** стабильные `data-testid`; contenteditable игнорирует часть
`execCommand`; синтетический keydown игнорируется (`isTrusted`), но
send-клик и `insertParagraph` работают.
**Qwen:** Monaco Editor (`.view-line`), NBSP (U+00A0) — нормализация
обязательна. Inline-код = `.qwen-markdown-codespan`.
**Gemini:** `code-block` (innerText); композер Quill (`.ql-editor`);
send-кнопка в `cdk-overlay-container` — `querySelector` не находит.
**DeepSeek:** assistant-сообщения = `.ds-markdown.ds-assistant-message-main-content`;
код = `<pre>`.
**Chrome/MV3:** SW усыпляется через ~30 с — долгие HTTP-операции
(`jobs wait`) рвут порт (`Receiving end does not exist`). Фикс —
`withAutoReconnect` в SW или keep-alive port.
`chrome.storage` теряется при потере permissions — сверять manifest.
Осиротевшие content-инжекты — `ctxAlive()` guard обязателен.
Фоновые вкладки троттлят таймеры.
**Windows/PowerShell:** pwsh из WindowsApps-пакета не исполним (ACL) —
MSI-шим. PSReadLine выключать. ConPTY Enter=CR.
`wsl --` без пайпов внутри (EOF-зависание). `wsl -l` выдаёт UTF-16LE.
**RouterOS:** dnsmasq nonwildcard без `list interface` не ограничивает
биндинг — обязательно `list interface 'lan'` + `notinterface 'wan'`.
**pytest:** `basetemp` вне Temp, `no:cacheprovider`.

---

## 11. Протокол работы LLM (self-edit)

Источник истины — НЕ память контекста, а git и файлы на диске.

**Протокол «ЧИТАЮ → СВЕРЯЮ → МЕНЯЮ → ВЕРИФИЦИРУЮ»:**
1. Перед правкой файла — прочитать фактическое состояние (через мост:
   `Get-Content` / `Select-String` / `git show`);
2. Сверить с представлением; если разошлось — СТРОПУЮ свой канон,
   строю по факту;
3. Правка — `@file`-каналом (буфер → панель → пин);
4. Верификация — line count + якоря + `ast`/`node --check`;
5. Только после зелёной петли — следующий шаг.

**Чек-лист выдачи канона:**
1. Импорты — все упомянутые имена объявлены;
2. Функции — вызовы и определения в одном пакете;
3. Поля классов — `Select-String` после вычистки;
4. Хвост файла — старт-блок на месте;
5. ID HTML ↔ JS — соответствие;
6. Непересечение пунктов пакета;
7. Якоря для контроля применения — в конце канона.

**Правила формата LLM-сообщений:**
- `@`-цели и `@`-команды — **ТОЛЬКО** в код-блоках (текстовые
  упоминания = ложные команды);
- **ОДИН** блок на сообщение (второй игнорируется);
- декоративные символы (стрелки/эмодзи) в блоках — запрещены
  (content-гард отсекает);
- длинные команды и интерактив — через `jobs` (см. п.6).

---

## 12. Журналы и тайминги команд

- `logs/journal.jsonl` — полный аудит: `exec_start` / `exec_end` с
  ISO-UTC `ts`, `exec_id`, состоянием и exit code.
- `logs/history.jsonl` — история для панели. Для исполненных команд
  хранит `exec_id` (связка с journal), `started` / `finished` (epoch),
  `started_at` / `finished_at` (локальное время) и `duration_ms`.
  `ts` / `date` — время запуска команды (для awaiting/rejected/file —
  время создания записи).
- Если команда не успела завершиться за `wait_seconds`, запись истории
  создаётся со `state=RUNNING`, а по завершении дополняется через
  `ExecRunner.on_finish` (`state`, `exit_code`, `finished`, `duration_ms`).