# agent-bridge — architecture

doc_version: 2.5 (strict RouterOS grammar, kill-switch, bypass prod_ok matrix, actual logs)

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

**Состояния доверия:** OFF → SOFT → FULL → FULL + `prod_ok`.
`prod_ok` — не отдельный режим, а разрешение на prod-цели внутри FULL.

**Ключевые гарантии:**
- default-deny: нераспознанная команда не может быть `auto`;
- destructive на prod не исполняется без `FULL` + `prod_ok`;
- STOP (`paused`) закрывает все пути запуска новых команд;
- RouterOS принимает только REST-путь и разрешённые флаги, а не произвольный shell;
- секреты подставляются при исполнении и маскируются в выводе, истории и журнале;
- каждое решение и каждый запуск оставляют след в `journal.jsonl`.

---

## 2. Схема работы

```
┌────────────────────────────── БРАУЗЕР ──────────────────────────────┐
│  Вкладка чата (content.js v18.4)      Вкладка панели (app.js v46)    │
│  • извлечение @-команд/@file          • карточки, пины, история      │
│  • SW-прокси /ext/*                   • xterm.js ← SSE /api/term     │
│  • SW-поллер событий                  • STOP / RESUME / BYPASS       │
└───────────────┬──────────────────────────────────┬───────────────────┘
                │ POST /ext/*                      │ /api/*
                ▼                                  ▼
┌──────────────────────── МОСТ: FastAPI 127.0.0.1:8765 ───────────────┐
│ main.py — транспорт и гейты:                                         │
│   token + Origin → paused? → /api/exec | /api/approve | /api/file    │
│   /api/type | /api/edit | /api/kill | /api/resume | /api/bypass/*    │
│   /ext/exec | /ext/file | /ext/events_since | /api/term (SSE)        │
│                                                                      │
│ Решение по команде:                                                  │
│   parse → resolve → validate → rewrite → classify → action           │
│        → bypass_allows → карточка | execute()                        │
│                                                                      │
│ runtime.py — состояние и сервисы:                                    │
│   ctx, EventBus(10000), BypassState, ApprovalStore, History,         │
│   SessionStats, AllQueue, handle_jobs, execute                       │
│                                                                      │
│ ExecRunner → ConPTY(pwsh) → OutputCapture → nonce-маркер             │
│   watcher: DONE | TIMEOUT | INTERRUPTED | ERROR | NEEDS_INPUT        │
└───────────────┬──────────────────────────────────────────────────────┘
                │ ssh / winrm / curl (RouterOS REST)
                ▼
     [VPS Linux] [WinRM-хосты] [MikroTik RouterOS] [Local pwsh]
```

Строгий порядок решения одной команды:

```
raw → auth → paused → parse → target → validate → secrets → rewrite
    → tier → action → bypass → card/PIN → execute → journal/history
```

---

## 3. Структура проекта

```
agent-bridge/
├── server/
│   ├── main.py                 # FastAPI: роуты, lifespan, paused-гейты, mount
│   ├── runtime.py              # ctx, EventBus, BypassState, bypass_allows,
│   │                           # History, AllQueue, handle_jobs, execute
│   ├── config.py               # app.yaml + load_yaml
│   ├── terminal/
│   │   ├── session.py          # ConPTY (pywinpty), OutputCapture, wait_ready
│   │   ├── vt.py               # OutputCapture (истина) + pyte (экран)
│   │   ├── wrapper.py          # обёртка v3: IEX-однострочник, nonce
│   │   ├── marker.py           # _RDY..., guess_prompt, clean_output
│   │   └── init.ps1            # UTF-8, пейджеры off, prompt BRIDGE>
│   ├── router/
│   │   ├── targets.py          # hosts.yaml, @alias/@all, rewrite;
│   │   │                       # строгая грамматика @mt_N, _ps_quote
│   │   ├── validate.py         # multiline, exit, TUI, redirect
│   │   ├── policy.py           # tier-классификатор, матрицы, overlays
│   │   ├── secrets.py          # {{alias}}: resolve + mask
│   │   └── pipeline.py         # raw → plan; ConfigError → target_syntax
│   ├── state/
│   │   ├── runner.py           # EXEC-наблюдатель: маркер, NEEDS_INPUT
│   │   ├── store.py            # ApprovalStore: карточки, пин-коды
│   │   └── journal.py          # journal.jsonl — полный аудит
│   └── ui/static/
│       ├── app.js              # панель, v46
│       ├── index.html
│       ├── style.css
│       └── vendor/xterm.js
├── extension/                  # MV3, manifest 0.7.1
│   ├── content.js              # v18.4: адаптеры, извлечение, авто-отправка
│   ├── background.js           # SW-прокси, токен, поллер событий
│   ├── popup.html / popup.js
│   └── manifest.json
├── config/
│   ├── app.yaml                # порты, pty, токен, таймауты
│   ├── hosts.yaml              # ЦЕЛИ (ssh/winrm/routeros), теги
│   ├── policies.yaml           # scopes, overlay тегов
│   └── secrets.yaml            # {{alias}} (gitignore)
├── docs/
│   └── architecture.md         # этот файл
├── bootstrap/
│   └── llm_contract.md         # правила для LLM, v.3
├── tests/                      # pytest: 175+ тестов
│   ├── test_router.py          # RouterOS-грамматика, tiers, bypass
│   ├── test_paused.py          # kill-switch, paused-гонки
│   ├── test_bypass_matrix.py   # prod_ok × destructive × endpoints
│   └── ...
└── logs/
    ├── journal.jsonl           # аудит решений и исполнения
    ├── history.jsonl           # история для панели
    ├── backups/                # бэкапы @file
    └── bridge.pid
```

---

## 4. Классификатор команд и безопасность

### 4.1 Уровни (tiers) и действия (actions)

| Tier          | Смысл               | Примеры                            |
| ------------- | ------------------- | ---------------------------------- |
| `read_only`   | Ничего не меняет    | `ls` , `Get-Date` , `ufw status`   |
| `reversible`  | Меняет, но обратимо | `touch` , `cp` , `New-Item`        |
| `system`      | Системные настройки | `sudo` , `reg add` , `Set-Service` |
| `destructive` | Необратимо          | `rm -rf` , `dd` , `mkfs`           |

Действия:

| Action       | Что делает мост                                 |
| ------------ | ----------------------------------------------- |
| `auto`       | Исполняет сразу, карточку не создаёт            |
| `confirm`    | Создаёт карточку с кнопкой «Выполнить», без PIN |
| `confirm_id` | Создаёт карточку с PIN (2 цифры)                |

Важно: `tier` — это семантика **самой команды**, а не её обёртки.
`rewrite` (ssh/winrm/routeros) не влияет на классификацию. RouterOS-путь
без явных признаков мутации обычно попадает в fallback `reversible`
(см. §9.4).

### 4.2 Матрица tier → action

Текущий `config/policies.yaml`:

| Scope / условие      | `read_only`  | `reversible` | `system`     | `destructive` |
| -------------------- | ------------ | ------------ | ------------ | ------------- |
| `vps`                | `auto`       | `confirm`    | `confirm_id` | `confirm_id`  |
| `windows-local`      | `auto`       | `confirm_id` | `confirm_id` | `confirm_id`  |
| неизвестный scope    | `confirm_id` | `confirm_id` | `confirm_id` | `confirm_id`  |
| тег `prod` (overlay) | `auto`       | `confirm_id` | `confirm_id` | `confirm_id`  |

Правила применения:

1. `target`-override из `policies.yaml` (если задан) имеет приоритет;
2. иначе — матрица scope;
3. иначе — `confirm_id` (default-deny);
4. overlay по тегам может только **повышать** строгость:
   `auto < confirm < confirm_id`;
5. `prod` не повышает `read_only`: чтение с prod остаётся `auto`.

`files` есть в `DEFAULT_MATRIX` кода, но в текущем `config/policies.yaml`
scope `files` не задан; запись файлов идёт отдельным контуром `@file`.

### 4.3 Композитные команды

Команда разбивается по `;`, `|`, `||`, `&`, `&&` **вне кавычек**.
Классифицируется каждый сегмент; итоговый tier — строжайший.
`ForEach-Object`/`ForEach`/`%` исполняет переданный член или scriptblock,
поэтому такой сегмент никогда не `auto` (`guard:shell_syntax`).

Исключения: `&1`, `&2`, `&>` — часть redirect, а не разделитель команд.
Одиночный `&` — оператор фона в POSIX-шеллах, поэтому считается
разделителем.

### 4.4 Защёлки и issues pipeline

- `>` вне кавычек (кроме `2>&1`, `>&2` и записи в `/dev/null`, `NUL`,
  `$null`) поднимает `read_only` до `reversible`; `2> file`, `&> file` —
  тоже запись.
- Чтение чувствительных путей (`id_ed25519`, `/etc/shadow`, `.aws/credentials`,
  WireGuard, `x-ui.db`, `/proc/*/environ`, wildcard по `config/`) и
  PowerShell-конвейер `Get-ChildItem … | Get-Content` дают `confirm_id`
  (`hardgate:sensitive_path` / `sensitive_pipe`).
- `ssh`/`scp`/`sftp`/`plink` на `@local` дают безусловный `confirm_id`
  (`raw_remote`: обход реестра целей).
- `@file`-блоки из чата не исполняются: issue `data_block`.
- Неизвестная цель → issue `unknown_target`.
- Неизвестный секрет-алиас → issue `secret_alias`.
- Ошибка разбора RouterOS → issue `target_syntax`; команда не попадает
  в план и не исполняется.

### 4.5 Инварианты безопасности

1. **default-deny:** нераспознанное не может быть `auto`.
2. **nonce-маркеры** per-command, локальная генерация/печать, маскирование наружу.
3. **Обёртка v3** — одна строка: очередь ввода съедает многострочные маркеры.
4. **Секреты:** только `{{alias}}`, resolve при исполнении, mask всюду
   (все непустые секреты маскируются независимо от длины). Токен моста —
   mask-only: скрывается в выводе/журнале, но не резолвится как алиас.
5. **SSH-rewrite:** команда как данные (одинарные кавычки удваиваются);
   `BatchMode=yes`, `-T`, `ServerAliveInterval` против висяков.
6. **WSL:** `wsl --` без пайпов внутри; фильтрация на PS-стороне.
7. **Mount `/`** — последний маршрут (тест следит).
8. **`/ext/*`:** токен + `Origin: chrome-extension://`; из content — только GET.
9. **EventBus:** capacity 10000; `events_len` в `/api/health` помогает
   клиенту ресинхронизироваться после отставания.
10. **@-цели и @-команды** в тексте LLM-сообщений запрещены вне
    код-блоков (content-гард + decorative-валидатор + контракт).
11. **`/api/boot`:** same-origin (`Origin`, либо `Sec-Fetch-Site:
    same-origin`/`Referer` для GET без `Origin`) или расширение с точным
    `Origin`/`X-Bridge-Extension-Id` из allowlist (строка или список ID).
12. **Автономные циклы FULL** — без `alert/confirm/prompt` в content.
13. **Оператор** — единственный арбитр остановки (STOP/пины).
14. **WinRM:** `New-PSSession -Credential` — пароль не попадает в список
    процессов ОС.
15. **Секреты:** `$` разрешён (пароли Windows), кавычки и `\` запрещены.
16. **RouterOS (contract v.3):** только REST-путь + `-X`/`-H`/`-d`;
    полный URL, опасные символы и произвольные флаги отклоняются;
    путь/query percent-encoded; тело — валидный JSON; ошибка →
    `target_syntax`, без исполнения.
17. **Kill-switch:** `paused` ставится первым; `/api/exec`, `/api/type`,
    `/api/edit`, `/api/approve`, `/api/bypass/on`, `/api/file` отвечают 429;
    `execute()` и `AllQueue` повторно проверяют паузу перед `runner.start()`.
18. **Bypass prod_ok:** prod-проверка строго раньше destructive; FULL без
    `prod_ok` не исполняет destructive и мутации на prod — только карточка
    с PIN.
19. **@all:** серия всегда проходит через карточку; `AllQueue` проверяет
    паузу перед каждой целью.

### 4.6 Строгая логика решения (по пунктам)

1. **Транспорт и auth.** `/api/*` требует `X-Bridge-Token`; `/ext/*` —
   токен и `Origin: chrome-extension://<id>` либо `X-Bridge-Extension-Id`
   (ID из allowlist — строка или список); `/api/boot` — same-origin
   или расширение. Неверный токен/origin → 403.
2. **Kill-switch.** Если `ctx.paused` — новые команды не запускаются:
   `/api/exec`, `/api/type`, `/api/edit`, `/api/approve`, `/api/bypass/on`,
   `/api/file` → 429; `/ext/exec`, `/ext/file` → 200 с `ok:false` и
   текстом паузы. `/api/reject`, `/api/interrupt`, resize и read-only
   GET-эндпоинты остаются доступны.
3. **Разбор raw.** `@selector command`; без селектора — `local`.
4. **Цель.** `@all`/`@all:filter` — только ssh-цели; фильтр по scope или
   тегу; неизвестная цель → `unknown_target`, план пуст.
5. **Валидация.** `validate()`: multiline, `exit`, TUI, redirect и др.
   Любой issue блокирует исполнение.
6. **Секреты.** `vault.check()`: неизвестный `{{alias}}` → `secret_alias`.
7. **Rewrite.** Для каждой цели: ssh (квотирование), winrm (Base64
   UTF-16LE + PSCredential), routeros (строгая грамматика + curl),
   local (как есть). `ConfigError` → `target_syntax`; элемент не
   добавляется в план.
8. **Tier.** Классификация inner-команды: `destructive → system →
   read_only → fallback reversible`. Композит — строжайший сегмент.
9. **Action.** `target override → scope matrix → confirm_id`; overlay
   `prod` только повышает строгость.
10. **Защёлки.** `>` вне кавычек (кроме null-устройств) поднимает
    `read_only` до `reversible`; raw `ssh/scp/sftp/plink` на `@local` →
    `confirm_id`.
11. **Bypass-гейт.** Если bypass выключен → `False`. Иначе:
    prod-цель → `level == "full" and prod_ok`;
    destructive non-prod → `level == "full"`;
    остальное → `True`. Это единая точка истины для `/api/exec` и
    `/ext/exec`.
12. **Карточка или исполнение.**
    - `/api/exec`: `@all` → всегда карточка серии; multi-target без
      `@all` → 422; одиночная команда → карточка, если
      `action != "auto"` и `bypass_allows()` ложно; иначе `execute()`.
    - `/ext/exec`: multi-target → отказ «исполнение через панель»;
      одиночная → исполнение, если `(action == "auto" and not
      bypass.active)` или `(bypass.active and bypass_allows())`;
      иначе карточка.
    - Карточка хранит `action`, `bypass_soft`, `code` (2 цифры), `raw`,
      `rewritten_masked`.
13. **Approval.** `/api/approve`: `pop`; нет карточки → `already_done`;
    `action == confirm_id` и `not bypass_soft` → обязателен PIN (403,
    карточка возвращается); file → backup + запись; all → `AllQueue`;
    cmd → `execute()`.
14. **Правка карточки (`/api/edit`).** `paused` → 429; карточка есть?
    Нет → 404. Перепланировать `raw`: ошибка плана → 422; более одной
    цели → 422. Если новая команда стала `auto` — `pop` (гонка: уже
    исполнена → 404), journal `approval_edited` с `became_auto=true`,
    затем `execute(..., approved=True)` с `wait_seconds=15`. Иначе —
    `update` карточки (гонка → 404), journal `approval_edited`, ответ
    с новым `action`/`rewritten`. PIN при правке не запрашивается:
    карточка остаётся карточкой и требует подтверждения обычным путём.
15. **Execute.** Проверка `paused` → resolve секретов → `runner.busy()`
    (409) → сессия жива (503) → повторная проверка `paused` →
    `runner.start()` → nonce-маркер → watcher.
16. **Аудит.** `route` + `exec_start`; результат → `exec_end`; история →
    `history.jsonl`; события → EventBus. Подробности в §12.

---

## 5. Адаптеры LLM-чатов (5 каналов)

`content.js` (v18.5): таблица `ADAPTERS` по `hostname`. Popup-переключатели:
выключенный адаптер — content не активен на своём домене. После правки
селекторов требуются перезагрузка расширения (`chrome://extensions` ⟳) и
**F5** на вкладке чата.

| Домен               | lastMsg                                       | Код-блоки                                 | Input                            | Авто-отправка            |
| ------------------- | --------------------------------------------- | ----------------------------------------- | -------------------------------- | ------------------------ |
| `chat.z.ai`         | `.chat-assistant`                             | `.cm-content .cm-line` +                  | `#chat-input`                    | keydown Enter            |
|                     |                                               | `code:not(.codespan)`                     |                                  | (Stop→Send)              |
| `chatgpt.com`       | `[data-message-author-role="assistant"]`      | `.cm-content` / `pre code`                | `#prompt-textarea`               | кнопка send /            |
|                     |                                               |                                           |                                  | insertParagraph          |
| `chat.qwen.ai`      | `.qwen-chat-message-assistant`                | `.monaco-editor .view-line` + NBSP-норм.  | `textarea[class*=message-input]` | keydown Enter            |
| `gemini.google.com` | `model-response, response-container`          | `[data-test-id="code-content"]` /         | `.ql-editor`                     | keydown Enter            |
|                     |                                               | `code-block`                              |                                  |                          |
| `chat.deepseek.com` | `.ds-markdown.ds-assistant-message-main-cont  | `pre`                                     | `textarea#chat-input`            | keydown Enter            |
|                     | ent`                                          |                                           |                                  | (Stop→Send)              |

**Правила извлечения:**
- команда начинается с `@цель+пробел`; гард от `@name(...)` (декораторы);
- NBSP-нормализация (U+00A0 → пробел) для Monaco;
- декоративные символы (стрелки/эмодзи) вне кавычек — отсекаются
  (гард `hasDecorativeOutsideQuotes`);
- хвосты-пояснения после `;` — отсекаются;
- `@file`-блоки из чата не доставляются (канал: буфер → панель);
- дедуп `recentCmds` (30 с), **кроме** `jobs`-команд — их повтор нормален;
- для `jobs`-команд не применяется и гард `lastHash`: новое DOM-сообщение
  с тем же `jobs wait cmd_...` — это новый запрос; от повторной отправки
  того же сообщения каждые 700 мс защищает `sameMsg`;
- generation-gate: пока в композере видна кнопка Stop
  (`div[aria-label="Stop"]`, fallback
  `button.rounded-full span.size-3.rounded-xs`), команда не отправляется;
- positive done-gate: для DeepSeek дополнительно требуется видимая стрелка
  Send; адаптеры без `done`-селекторов считаются готовыми;
- стабилизация `stableTicks×2` + 2.5 с тишины после смены Stop → Send
  (не отправлять во время стрима и на паузах генерации);
- push-фильтр: событие с `adapter` доставляется только своему адаптеру.

**background.js:** прокси `sendMessage→fetch` (обход CORS), `getToken`,
`getBypassState`, heartbeat-релей, обработчик `grabLast`, SW-поллер
событий с пер-вкладочными курсорами (`tabCursors`).

**popup:** токен, Apply/OK, 5 чекбоксов адаптеров (`ad-zai`…`ad-deepseek`;
ключи хранения `ad_zai`…`ad_deepseek`), статус сервера, **кнопка
«⌂ Подхватить команду»** (`grabLast`) — принудительный подхват последней
команды из активной вкладки без F5.

---

## 6. Длительные команды и `jobs`

Если команда не завершилась за `wait_seconds` (60 с в `/ext/exec`),
мост возвращает `⏳ RUNNING` или `⏸ NEEDS_INPUT` и `exec_id`. Управление:

| Команда                         | Действие                                 |
| ------------------------------- | ---------------------------------------- |
| `@local jobs status <id>`       | Мгновенный статус + tail                 |
| `@local jobs wait <id> [sec]`   | Ждать до 60 с                            |
| `@local jobs type <id> <текст>` | Интерактивный ввод (только для активной) |
| `@local jobs kill <id>`         | Ctrl+C + добивание детей через 2 с       |

`jobs`-команды обслуживаются только в `/ext/exec` (из чата); при
`paused` они блокируются общим kill-switch-гейтом. В панели `jobs`-команды
не перехватываются — их нужно отправлять из чата.

При завершении `handle_jobs` публикует `exec_done` (с дедупом по
`ctx.exec_done_published`), гарантируя доставку финала в композер даже
если синхронный ответ `dispatchCmd` потерялся.

Если команда была запущена из чата через `/api/approve` (ожидание 20 с)
или `/ext/exec` и не успела завершиться за `wait_seconds`, сервер
запоминает метаданные чат-исполнения в `ctx.exec_adapters` (`exec_id →
adapter/source/target/display_cmd`). Watcher `ExecRunner` по завершении
вызывает `on_exec_finish`: дозаписывает историю и публикует финальный
`exec_done` тому же адаптеру, даже если HTTP-ответ уже вернул `RUNNING`.
Публикация идёт через `publish_exec_done_event` и дедуплицируется по
`exec_id`, поэтому `jobs status/wait`, синхронный ответ approve/ext и
`on_finish` не доставляют дубль.

---

## 7. Режимы BYPASS

`BypassState` хранит `active`, `level` (`off|soft|full`), `prod_ok`,
`started`, `counter`.

- `on(level, prod_ok)`: `active=true`; `prod_ok` сохраняется только при
  `level="full"`; в SOFT принудительно `false`.
- `off()`: сбрасывает `active`, `level="off"`, `prod_ok=false`, `counter=0`.

### 7.1 Единая матрица допуска

```python
def bypass_allows(item) -> bool:
    if not bp.active:
        return False
    if is_prod_target(item):                 # prod — строго первым
        return bp.level == "full" and bp.prod_ok
    if is_destructive_item(item):
        return bp.level == "full"
    return True
```

Смысл: bypass снимает карточку только там, где это разрешено матрицей.
Он не отменяет `prod_ok` и не отменяет проверку destructive на prod.

### 7.2 Действия по tiers + bypass

Для **non-auto команд** (мутаций):

| Tier          | Цель     | OFF                                                                             | SOFT              | FULL, `prod_ok=false` | FULL, `prod_ok=true` |
| ------------- | -------- | ------------------------------------------------------------------------------- | ----------------- | --------------------- | -------------------- |
| `reversible`  | non-prod | по матрице scope: `vps` — карточка, `windows-local` /неизвестный — карточка+PIN | auto              | auto                  | auto                 |
| `system`      | non-prod | карточка+PIN                                                                    | auto              | auto                  | auto                 |
| `destructive` | non-prod | карточка+PIN                                                                    | карточка, без PIN | auto                  | auto                 |
| `reversible`  | prod     | карточка+PIN                                                                    | карточка, без PIN | карточка+PIN          | auto                 |
| `system`      | prod     | карточка+PIN                                                                    | карточка, без PIN | карточка+PIN          | auto                 |
| `destructive` | prod     | карточка+PIN                                                                    | карточка, без PIN | карточка+PIN          | auto                 |

`read_only` (`action=auto`) в обычном режиме карточку не создаёт, но в
чате есть перестраховочный нюанс: при активном bypass prod-цель в
`/ext/exec` может получить карточку без PIN; панель `/api/exec` для
`action=auto` исполняет сразу.

| Путь               | Цель | OFF  | SOFT              | FULL, `prod_ok=false` | FULL, `prod_ok=true` |
| ------------------ | ---- | ---- | ----------------- | --------------------- | -------------------- |
| панель `/api/exec` | prod | auto | auto              | auto                  | auto                 |
| чат `/ext/exec`    | prod | auto | карточка, без PIN | карточка, без PIN     | auto                 |

Пояснения:

- **SOFT-карточка** имеет `bypass_soft=true` → PIN не требуется, только
  кнопка «Выполнить».
- **FULL-карточка** имеет `bypass_soft=false` → для `confirm_id` нужен PIN.
- **@all** — исключение: серия всегда проходит через карточку. В SOFT —
  без PIN, в OFF/FULL — с PIN. Bypass не автоисполняет серию.
- **FULL + `prod_ok=true`** — единственная комбинация, где одиночная
  destructive-команда на prod исполняется без карточки. Серия `@all`
  всегда проходит через карточку (см. выше).

### 7.3 Включение, выключение, авто-отправка

**Включение/выключение:** панель ⚡ BYPASS → модалка (уровень, prod-галка,
3 кнопки: Отмена / Включить / Выключить). Выключение также через ⛔ STOP.

UI предупреждает:

- FULL без `prod_ok`: «destructive on prod targets will still require pin»;
- FULL + `prod_ok`: «full autonomy, including destructive and prod».

Бейдж панели: `BYPASS soft`, `BYPASS full`, `BYPASS full+prod`.
В FULL расширение автоматически отправляет вставленный отчёт в чат через
20 с (`maybeAutoSend`), если вкладка не отключена и `__BYPASS_FULL__`
активен. Это не зависит от `prod_ok` — уровень остаётся `full`.

---

## 8. Потоки запрос → ответ

### 8.1 Команда из чата (auto / bypass)

LLM → блок → content (стабилизация, дедуп) → SW `POST /ext/exec` →
`pipeline.plan` → `bypass_allows` → `execute()` → runner → маркер →
reply → `fillInput` → (в FULL) авто-отправка через 20 с.

Если `action != auto` и bypass не разрешает — создаётся карточка; ответ
чата содержит PIN и просьбу подтвердить в панели.

### 8.2 Мутация из чата (карточка)

`plan` → `confirm`/`confirm_id` → карточка (`meta.adapter` = отправитель) →
`reply` с PIN (если нужен) → оператор: панель, PIN → `execute()` →
`publish(exec_done, adapter=...)` → SW-поллер → content → `fillInput` →
(в FULL) авто-отправка.

### 8.3 Файл

Блок → буфер → панель «📋 Из буфера» → `/api/file` или `/ext/file`
(sha256, проверка пути, бэкап при перезаписи) → карточка → PIN → запись →
`publish(file_done)` → push в чат.

### 8.4 Дедуп ext-команд

Ключ `(msg_hash, окно 90 с)`. То же сообщение в окне = дубль;
позже = осознанный повтор. Content при `duplicate` — retry с
пересолом hash (до 3 раз).

### 8.5 Ручной ввод

Печать в xterm → буфер 25 мс → `/api/type` → ConPTY.
При `paused` ввод блокируется в UI (`onData` + `disableStdin`) и на
сервере (429). Интерактивные сессии — ручной режим, мост — только
транспорт.

### 8.5.1 Auto-fit терминала

`fitTerminal()` измеряет `.xterm-viewport` и размер ячейки, считает
`cols/rows`, вызывает `term.resize()` и `POST /api/term/resize`.
Сервер применяет размер к реальному PTY (`setwinsize`) и к pyte
(`Screen.resize`). `/api/state` отдаёт фактический размер сессии, а не
значение из `config/app.yaml`. Пересчёт — при старте, `ResizeObserver`
и `window.resize` (debounce 120 мс); при расхождении с сервером панель
считает локальный fit источником истины и повторно синхронизирует PTY.

### 8.6 Аварийный контур (kill-switch)

Порядок STOP (`POST /api/kill`):

1. `ctx.paused = true` — **первым**, чтобы новые запросы сразу видели kill;
2. `runner.interrupt()` — Ctrl+C активной команде;
3. `approvals.clear()` — снять все карточки;
4. `bypass.off()` — выключить bypass;
5. journal `kill`, EventBus `killed`.

Поведение при `paused=true`:

| Путь                                                                                      | Ответ                                     |
| ----------------------------------------------------------------------------------------- | ----------------------------------------- |
| `/api/exec` , `/api/type` , `/api/edit` , `/api/approve` , `/api/bypass/on` , `/api/file` | 429 `paused (kill switch) — /api/resume`  |
| `/ext/exec` , `/ext/file`                                                                 | 200 `{ok:false, reply_text:"⏸ пауза..."}` |
| `/api/reject` , `/api/interrupt` , `/api/term/resize` , read-only GET                     | разрешены                                 |

Дополнительно:

- `execute()` проверяет `paused` на входе и повторно перед `runner.start()`
  (закрывает окно, пока резолвились секреты/проверялась занятость);
- `AllQueue.run()` проверяет `paused` перед каждой целью и перед стартом;
- `/api/kill` ставит `paused` до `interrupt()`, а не после;
- панель блокирует ввод в терминал, меняет подсказку на «⏸ ПАУЗА» и
  показывает кнопку RESUME;
- `POST /api/resume` снимает `paused` и пишет journal `resume`.

### 8.7 Серия `@all`

`@all` из чата отклоняется: «multi-target/@all — исполнение через панель».
В панели серия всегда создаёт карточку (`kind=all`), даже при активном
FULL. После подтверждения `AllQueue` исполняет цели последовательно:

- перед каждой целью: `paused` → `runner.busy()` → сессия жива;
- при паузе текущая и все оставшиеся цели получают `error` (исполнение
  не начинается);
- при занятости терминала или смерти сессии текущая цель получает
  `error`, серия прерывается (оставшиеся в результат не попадают);
- по завершении публикуется `all_done` с результатами по целям.

---

## 9. Обёртки целей (карты обслуживаемых хостов)

Тип цели задаётся в `config/hosts.yaml` (поле `type`). Если у цели есть
пароль (WinRM/RouterOS), в `hosts.yaml` указывается имя алиаса
(`password: p_win`), а сам пароль — в `config/secrets.yaml`
(`p_win: "Pa$$w0rd"`).

### 9.1 SSH (Linux, OpenWrt)

`type: ssh`, `host`, `user`, `port`, опционально `identity`, `tty`.
`rewrite` строит:

```
ssh -i '...' -p 22 -o BatchMode=yes -o ConnectTimeout=10 \
    -o ServerAliveInterval=10 -o ServerAliveCountMax=2 -T \
    'user@host' 'команда'
```

Команда передаётся как данные: одинарные кавычки внутри удваиваются.
`tty: true` — только для интерактивных установщиков.

### 9.2 PowerShell (local)

`type: powershell` — без обёртки, исполняется в текущей ConPTY-сессии.
`@local` — цель по умолчанию, если селектор не указан.

### 9.3 WinRM (Windows-хосты)

`type: winrm`, `host`, `user`, `port` (5985), `password`.
Per-command `New-PSSession` + `Invoke-Command -Session`.
Команда кодируется в **Base64 (UTF-16LE)**, чтобы избежать проблем с
кавычками и экранированием. Пароль передаётся через `PSCredential`
(не светится в списке процессов ОС). Сессия закрывается в `finally`.
Вывод очищается от CLIXML.

### 9.4 RouterOS (MikroTik) — REST API

`type: routeros`, `host`, `user` (admin), `port` (443), `password`,
`protocol` (`https` по умолчанию, `http` — только LAN).

Строгая грамматика `@mt_N` (contract v.3):

```
[ -X METHOD ] [ -H '...' ] [ -d|--data-raw '<json>' ] /rest-path[?query]
```

| Элемент   | Правило                                                                                                                                                           |
| --------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-X`      | `GET` , `POST` , `PATCH` , `PUT` , `DELETE` ; только один раз                                                                                                     |
| Путь      | начинается с `/` (префикс добавляется автоматически); допустимы `\w . ~ / * : @ ! % + , -` ; query — `\w . ~ / * : @ ! & = % ? + , -` ; путь/query                |
|           | percent-encoded                                                                                                                                                   |
| Тело      | только в одинарных кавычках; валидный JSON; нормализуется в compact; если тело есть, а `-X` нет — `POST`                                                          |
| `-H`      | только `Content-Type` /`Accept: application/json` (опционально `charset=utf-8` ); значение в кавычках                                                             |
| Кавычки   | одинарные — данные; двойные допустимы только для `-H` , внутри двойных запрещены `$` и backtick                                                                   |
| Запрещено | `;` , `$` , backtick, кавычки, пробелы, `\|` , `>` , `<` , `(` , `)` , `{` , `}` , `#` , `\` , лишние флаги/токены, multiline                                     |
| Ошибка    | `ConfigError` → issue `target_syntax` ; команда не исполняется                                                                                                    |

Примеры:

```
@mt1 /system/resource
@mt1 -X PATCH -d '{"disabled":"true"}' /interface/ether1
@mt1 -X POST -H 'Content-Type: application/json' -d '{"name":"x"}' /interface
```

Rewrite:

```
curl -sk -u 'admin:{{p_mt}}' -X PATCH \
  -d '{"disabled":"true"}' \
  -H 'Content-Type: application/json' \
  'https://192.168.88.1/rest/interface/ether1'
```

Особенности:

- `-sk`: `-s` (silent) + `-k` (TLS-проверка отключена). Только LAN;
  `www`/`www-ssl` не выставлять в интернет.
- Пароль — через `-u 'user:{{alias}}'`, не в URL; в журнале/истории
  маскируется.
- `Content-Type: application/json` добавляется автоматически для
  POST/PATCH/PUT и при наличии тела, если заголовок не задан.
- `-H`, `--data-raw`, `-d` — исторические формы сохранены.
- Полный URL (`https://evil/...`) отклоняется: SSRF на чужой хост
  невозможен, URL в query остаётся данными для RouterOS.

**Важно про tier:** классификатор смотрит на текст команды, а не на
HTTP-метод. Сейчас `@mt_N` GET/PATCH/PUT/POST/DELETE (если в тексте нет
destructive/system-паттернов) попадают в fallback `reversible`:
- non-prod → `confirm` (карточка без PIN);
- prod (overlay) → `confirm_id` (PIN).

Это консервативный default-deny, но не «все мутации RouterOS всегда с
PIN». Если требуется PIN на каждую мутацию RouterOS, нужно добавить
правило в `policy.py` (отдельная задача).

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
код = `<pre>`. Во время генерации — `div[aria-label="Stop"]`; после завершения
видна стрелка Send (`div[role="button"] svg path[d^="M8.3125 0.980206"]`).
`done` — положительный признак: пока стрелка не видна, polling и `grabLast`
ждут. При смене разметки правится только `done` в `config/adapters.json`.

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
Контракт LLM: `bootstrap/llm_contract.md` (v.3).

**Протокол «ЧИТАЮ → СВЕРЯЮ → МЕНЯЮ → ВЕРИФИЦИРУЮ»:**

1. Перед правкой файла — прочитать фактическое состояние (через мост:
   `Get-Content` / `Select-String` / `git show`);
2. Сверить с представлением; если разошлось — отбрасываю свой канон,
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
- длинные команды и интерактив — через `jobs` (см. §6).

---

## 12. Журналы, события и тайминги

### 12.1 `logs/journal.jsonl` — полный аудит

Каждая запись получает ISO-UTC `ts` от `Journal.append`. Основные события:

| Категория  | События                                                                         | Ключевые поля                                                                  |
| ---------- | ------------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| Исполнение | `exec_start` , `exec_end` , `needs_input` , `watch_cancelled` ,                 | `exec_id` , `command` (masked), `state` , `exit_code` , `output_tail` , `kind` |
|            | `interrupted_empty` , `kill_children`                                           | , `line`                                                                       |
| Маршрут    | `route`                                                                         | `exec_id` , `raw` , `target` , `tier` , `action` , `rule` , `approved`         |
| Карточки   | `approval_created` , `approval_edited` , `approval_approved` ,                  | `approval_id` , `raw` , `target` /`targets`, `tier` , `action` , `source` ,    |
|            | `approval_rejected` , `approve_miss` , `approve_busy`                           | `adapter` , `bypass_soft` , `edited` , `became_auto`                           |
| Файлы      | `file_written`                                                                  | `approval_id` , `path` , `backup` , `bytes`                                    |
| Ext-канал  | `ext_command`                                                                   | `adapter` , `raw` , `msg_hash` , `url` , `target` , `tier` , `action` ,        |
|            |                                                                                 | `executed` , `bypass` , `rejected`                                             |
| Jobs       | `jobs_miss` , `jobs_status` , `jobs_wait` , `jobs_wait_terminal_already` ,      | `op` , `exec_id` , `adapter` , `state` , `waited`                              |
|            | `jobs_reject_not_current` , `jobs_type` , `jobs_kill`                           |                                                                                |
| Управление | `kill` , `resume` , `bypass_on` , `bypass_off`                                  | `interrupted` , `cleared` , `level` , `prod_ok`                                |

### 12.2 `logs/history.jsonl` — история для панели

Для исполненных команд хранит связку с journal по `exec_id` и тайминги:

- `id` — `h_...`;
- `raw`, `target`, `state`, `tier`, `action`;
- `exec_id` — связка с `journal.jsonl`;
- `started` / `finished` — epoch;
- `started_at` / `finished_at` — локальное время;
- `duration_ms` — длительность;
- `ts` / `date` — время запуска; для awaiting/rejected/file — время
  создания записи.

Если команда не успела завершиться за `wait_seconds`, запись истории
создаётся с текущим `state` (`RUNNING` или `NEEDS_INPUT`), а по
завершении дополняется через
`ExecRunner.on_finish` (`on_exec_finish` → `History.finish_exec`):
`state`, `exit_code`, `finished`, `finished_at`, `duration_ms`.
Тот же `on_exec_finish` публикует отложенный `exec_done` для
чат-исполнений (см. §6). Файл переписывается с сохранением остальных
строк, поэтому старый аудит не теряется.

### 12.3 EventBus — события для панели и расширения

In-memory, capacity 10000. Основные `kind`:

| `kind`                    | Когда                                  | Полезная нагрузка                                                                                        |
| ------------------------- | -------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `exec_done`               | команда завершилась / опубликован      | `source` , `adapter` , `exec_id` , `raw` , `target` , `state` , `exit_code` , `output_tail` ,            |
|                           | финал                                  | `reply_text`                                                                                             |
| `all_done`                | завершилась серия `@all`               | `results` по целям                                                                                       |
| `file_done`               | файл записан                           | `path` , `backup` , `bytes` , `sha256`                                                                   |
| `rejected`                | карточка отклонена                     | `approval_id` , `raw` , `adapter`                                                                        |
| `killed`                  | сработал STOP                          | `interrupted` , `cleared`                                                                                |
| `bypass_on` /             | смена bypass                           | `level` , `prod_ok` (только `bypass_on` )                                                                |
| `bypass_off`              |                                        |                                                                                                          |

Набор полей `exec_done` зависит от источника: `approve`/`ext` передают
`target`, публикация из `jobs` — только `exec_id`, `raw`, `state`,
`exit_code`, `output_tail`, `reply_text`.

`/api/health` отдаёт `events_len` (последний id), чтобы клиент мог
ресинхронизироваться после отставания. `/ext/events_since/{since}` и
`/ext/events` — точки чтения для SW-поллера.
