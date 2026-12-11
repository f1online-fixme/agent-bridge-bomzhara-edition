# Аудит Python-проекта `agent-bridge` (2026-12-07)

Объект проверки: `C:\my_projects\agent-bridge` (FastAPI-мост между LLM web-чатом и ConPTY/SSH/WinRM/RouterOS).  
Базовый прогон штатных тестов (`pytest`): **175/175 PASS** (`2` в `tests/test_app_structure.py`, `134` unit-тестов, `39` HTTP-тестов `TestClient`).  
Дополнительный аудит-набор (`audit_tests.py` + `audit_http_tests.py`): **67 сценариев** (**12 PASS**, **55 FAIL**).

## 1. Проверка зависимостей и окружения

1. **Сломанный проектный `.venv` (`C:\my_projects\agent-bridge\.venv\pyvenv.cfg`)**
   - **Проблема:** `home` жёстко указывает на `C:\Users\HP\AppData\Local\Programs\Python\Python312`, из-за чего `.venv\Scripts\python.exe` не запускается на текущем хосте (`No Python at ...`). `start_srv.ps1` обходит это через fallback на системный Python, но прямой запуск `.venv` сломан.
   - **Серьёзность:** Medium.
   - **Исправление:** Удалить переносимый `.venv` из репозитория и пересоздавать локально через `python -m venv .venv` (добавив `.venv/` в деплой-инструкцию).

2. **Отсутствие верхних границ в `requirements.txt` и deprecation `TestClient`**
   - **Проблема:** Незафиксированные версии (`fastapi>=0.110`, `uvicorn[standard]>=0.29`, `httpx>=0.27`) на актуальных пакетах (`fastapi 0.162.0`, `starlette 1.10.0`, `httpx 0.28.1`) вызывают `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead.` На Windows в изолированном окружении `TestClient` также блокируется на `ProactorEventLoop._make_self_pipe`.
   - **Серьёзность:** Low.
   - **Исправление:** Зафиксировать совместимые диапазоны (или добавить `httpx2`/lockfile `requirements.lock`) и вынести `pytest-cov` в dev-зависимости.

3. **Устаревший `scripts/watchdog.ps1` и пути/секреты в `config/`**
   - **Проблема:** В `scripts/watchdog.ps1` зашиты старый путь `C:\my-projects\agent-bridge`, `.venv\Scripts\python.exe` и неактуальный `$token = "dev-token-1"`. В `config/hosts.yaml` `identity` указывает на `C:\Users\HP\.ssh\...`, а в `config/secrets.yaml` задан односимвольный секрет `len_pswd: 1`.
   - **Серьёзность:** Medium.
   - **Исправление:** Определять `$root` через `$PSScriptRoot`, читать токен из `config/token.secret` и вынести хост-зависимые пути в шаблон/переменные окружения.

## 2. Найденные проблемы — Critical

### C1. Обход политики безопасности (`auto` вместо `confirm_id`) из-за парсинга экранированных кавычек
- **Где:** `server/router/policy.py` (`_split_segments`), `server/router/validate.py` (`_segments`, `has_unquoted_redirect`)
- **Описание:** Парсеры закрывают строковый литерал на первой же кавычке `q`, игнорируя `\"` (bash/SSH) и `` `" `` (PowerShell). Следующая реальная закрывающая кавычка ошибочно открывает строку, и весь хвост (`; ...`, `> ...`) считается «внутри кавычек».
- **Входные данные:** `@vps1 echo "a \" b"; curl http://evil.com`, `@local echo "a `" b"; Invoke-WebRequest http://evil.com`, `@local echo "a `" b" > C:\pwn.txt`
- **Ожидаемое vs фактическое:** `tier=reversible, action=confirm_id` (и `has_unquoted_redirect=True`). Фактически весь текст попадает в один сегмент, совпадает с `^echo\b` → **`tier=read_only, action=auto`** (`redirect=False`).
- **Исправление:** Пропускать escape-пары (`\"`, `` `" ``, `''` в `'...'`) внутри цикла парсинга кавычек перед проверкой `ch == q`.

### C2. Обход `read_only` (`auto`) через `$()` / backticks и неполные whitelist-паттерны
- **Где:** `server/router/policy.py` (`DEFAULT_READ_ONLY`, `_classify_segment`)
- **Описание:** Паттерны `echo`, `Get-*`, `Select-*`, `Where-*`, `find`, `git branch` не блокируют подвыражения `$(...)`, `` `...` ``, scriptblock `{...}` и опасные флаги.
- **Входные данные:** `@local echo $(New-Item C:\pwn.txt)`, `@vps1 find /tmp -execdir touch /tmp/pwn \;`, `@vps1 git branch -D main`
- **Ожидаемое vs фактическое:** `reversible`/`destructive` и запрос подтверждения. Фактически все три команды классифицируются как **`read_only` → `auto`**.
- **Исправление:** Запретить `read_only`, если вне `'...'` есть `$(`, `` ` `` или `{`; в `DEFAULT_READ_ONLY` добавить `-execdir`/`-okdir`/`-fprint`/`-fprintf`/`-fls` в negative lookahead `find` и убрать `branch` / `diff --output` из `git` `auto`.

### C3. Инъекция произвольных команд через `jobs type` (гонка и запись в `RUNNING`-сессию)
- **Где:** `server/runtime.py` (`handle_jobs`, ветка `op_l == "type"`)
- **Описание:** `jobs type` разрешён при `runner.current_id == exec_id` независимо от `rec.state` (включая `RUNNING`), не вызывает `validate()`, допускает многострочный ввод `\n`, игнорирует `@target` и не блокирует гонку завершения команды — текст уходит в stdin PowerShell как новая команда без `PolicyEngine` и `ApprovalStore`.
- **Входные данные:** `@vps1 jobs type cmd_0123456789 echo pwn\nrm -rf /` во время `Start-Sleep 5`.
- **Ожидаемое vs фактическое:** Отказ (не `NEEDS_INPUT` / не `@local` / multiline). Фактически `ok: True`, текст отправлен в ConPTY stdin.
- **Исправление:** Требовать `rec.state == "NEEDS_INPUT"`, `@target == local`, отсутствие `\n`/`\r`/control-символов и проверять `current_id` под локом записи.

### C4. Повреждение и потеря записей `journal.jsonl` при многопоточной записи
- **Где:** `server/state/journal.py` (`Journal.append`)
- **Описание:** `append()` вызывается без `threading.Lock()` одновременно из event-loop, потока `ExecRunner._watch`, таймера `_kill_children` и sync-эндпоинтов.
- **Входные данные:** Стресс-тест: 16 потоков × 200 конкурентных вызовов `Journal.append(...)` (3200 записей).
- **Ожидаемое vs фактическое:** 3200 валидных JSONL-строк. Фактически: **57 битых JSONL-строк** и **потеря 180 записей** (3020 строк вместо 3200).
- **Исправление:** Добавить `self._lock = threading.Lock()` в `Journal.__init__`, сериализовать строку с `default=str` до открытия файла и писать под `with self._lock:`.

## 3. Найденные проблемы — High

### H1. Падение HTTP 500 и потеря карточки подтверждения в `hmac.compare_digest` при не-ASCII
- **Где:** `server/main.py` (`require_token`, `api_approve`)
- **Описание:** `hmac.compare_digest(str, str)` бросает `TypeError` на не-ASCII строках. В `api_approve` карточка извлекается через `pop()` до проверки PIN, поэтому при исключении не возвращается через `add_back()` и теряется навсегда.
- **Входные данные:** Заголовок `X-Bridge-Token: b"\xe9\xe9"` или `POST /api/approve` с `{"id": "...", "typed": "фф"}`.
- **Ожидаемое vs фактическое:** `HTTP 403` и сохранение карточки. Фактически `HTTP 500 Internal Server Error` и `card_preserved=False`.
- **Исправление:** Сравнивать через `.encode("utf-8")`: `hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))`.

### H2. Вечный deadlock `ExecRunner` при ошибке записи в PTY-сессию
- **Где:** `server/state/runner.py` (`ExecRunner.start`)
- **Описание:** `self.current_id = exec_id` выставляется до `self.session.write(...)` и запуска потока `_watch`. При `OSError` на записи `_watch` не запускается и `current_id` не сбрасывается.
- **Входные данные:** Вызов `runner.start("echo hi")`, когда `session.write` бросает `OSError("broken pipe")`.
- **Ожидаемое vs фактическое:** Проброс ошибки и `runner.busy() == False`. Фактически `runner.busy() == True` навсегда (`409 terminal busy`).
- **Исправление:** Обернуть `session.write(...)` и запуск потока в `try/except`, сбрасывая `self.current_id = None` и `rec.state = "ERROR"` при сбое.

### H3. `SecretVault`: `\n` в секрете, порча текста `len_pswd: 1`, порядок масок и WinRM base64
- **Где:** `server/router/secrets.py` (`_VALUE_RE`, `SecretVault.mask`), `server/router/targets.py` (`rewrite` для `winrm`)
- **Описание:** `_VALUE_RE` использует `$` вместо `\Z` (допускает `\n` в конце значения); `mask()` не сортирует секреты по убыванию длины (при `short_p="abc"`, `long_p="abc-123"` получается `"token={{short_p}}-123"`) и при `len_pswd: 1` портит `"exit 1; port 1"` → `"exit {{len_pswd}}; port {{len_pswd}}"`; для `winrm` команда кодируется в base64 до `vault.resolve()`, поэтому `{{secret}}` не подставляется.
- **Входные данные:** `secrets.bad = "abc\n"`, `mask("token=abc-123")`, `@t490 Write-Output {{tg_bot_token}}`.
- **Ожидаемое vs фактическое:** `SecretError` для `\n`, `"token={{long_p}}"`, подстановка секрета в WinRM. Фактически `\n` принят, частичная маскировка, секрет не подставлен (`used={'len_pswd'}`).
- **Исправление:** Заменить `$` на `\Z`, сортировать секреты в `mask()` по `len(v)` убыванию, передавать секреты WinRM до кодирования (или через PS-переменные).

### H4. `api_approve(wait_seconds=0)` публикует `exec_done` с `state="RUNNING"` и `exit_code=None`
- **Где:** `server/main.py` (`api_approve`)
- **Описание:** При подтверждении из UI (`wait_seconds=0`) `execute()` возвращает `state="RUNNING"`, но `api_approve` сразу публикует `exec_done` в `ctx.bus`, отправляя в расширение пустой ответ `exit None`.
- **Входные данные:** `POST /api/approve` с `wait_seconds=0` для команды от адаптера `zai`.
- **Ожидаемое vs фактическое:** Публикация `exec_done` только при `state in TERMINAL_STATES`. Фактически публикуется `exec_done` с `state='RUNNING', exit_code=None`.
- **Исправление:** Публиковать `exec_done` в `api_approve` только если `res["state"] in TERMINAL_STATES`.

### H5. Блокирующий `threading.Event.wait(0.3)` внутри `async def ext_events`
- **Где:** `server/main.py` (`ext_events`), `server/runtime.py` (`EventBus.wait`)
- **Описание:** `ctx.bus.wait(0.3)` синхронно блокирует event-loop Uvicorn на 300 мс на каждом idle-тике SSE. Также связка `wait()` + `clear()` имеет гонку и может терять события при нескольких подписчиках.
- **Входные данные:** `GET /ext/events` при отсутствии новых событий.
- **Ожидаемое vs фактическое:** Асинхронное ожидание (`asyncio.Event` / `to_thread`). Фактически `sync_blocking_in_async=True`.
- **Исправление:** Перевести ожидание в `EventBus` на `asyncio.Event` (пробуждение через `loop.call_soon_threadsafe`) или счётчик версий в `asyncio.to_thread`.

### H6. Пробелы валидации `validate.py`: `EXIT`, табуляция, `exit(0)` и `top`/`less`/`watch` во 2-м сегменте
- **Где:** `server/router/validate.py` (`_FOREVER`, `validate`)
- **Описание:** Проверка `exit` чувствительна к регистру и режет только по `" "`; правила `watch`, `top`, `htop`, `less`, `more` заякорены на `^` всей команды, а не сегмента.
- **Входные данные:** `'EXIT 0'`, `'exit\t0'`, `'exit(0)'`, `'ls; watch ls'`, `'echo hi; top'`, `'cat big.log | less'`.
- **Ожидаемое vs фактическое:** Отклонение с кодами `exit_forbidden` / `infinite`. Фактически `validate()` возвращает `[]`.
- **Исправление:** Проверять `re.match(r"^(?:exit|logout)(?:\b|\()", s, re.I)` и применять `_FOREVER` к каждому сегменту `_segments(command)`.

### H7. Потеря карточки при сбое записи файла в `api_approve` и отсутствие запрета Win-device имён
- **Где:** `server/main.py` (`api_approve`), `server/runtime.py` (`_create_file_approval`)
- **Описание:** `_create_file_approval` принимает зарезервированные имена Win32 (`C:\CON`, `C:\NUL`, `C:\PRN`) и UNC-пути (`\\...`, где `Path(p).exists()` до апрува вызывает SMB-запрос). В `api_approve` при сбое `write_text` карточка уже удалена через `pop()`.
- **Входные данные:** `POST /api/file` с `path='C:\\CON'` или сбой `write_text` в `api_approve`.
- **Ожидаемое vs фактическое:** `HTTP 422` для `C:\CON` и возврат карточки `add_back(ap)` при ошибке записи. Фактически `/api/file` возвращает `HTTP 200`.
- **Исправление:** Запретить Win32 device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1..9`, `LPT1..9`) и перенести `pop()` после успешной записи (или возвращать в `except OSError:`).

### H8. `/ext/*` доверяют любому `chrome-extension://*`, игнорируя `extension_id`
- **Где:** `server/main.py` (`ext_command`, `ext_exec`, `ext_file`)
- **Описание:** В отличие от `/api/boot`, маршруты `/ext/*` проверяют только `origin.startswith("chrome-extension://")`, позволяя доступ любому стороннему расширению Chrome.
- **Входные данные:** `POST /ext/exec` с заголовком `origin: chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`.
- **Ожидаемое vs фактическое:** `HTTP 403`. Фактически `HTTP 200`.
- **Исправление:** При заданном `ctx.cfg["auth"]["extension_id"]` требовать `origin == f"chrome-extension://{ext_id}"`.

## 4. Найденные проблемы — Medium

### M1. Ложноположительная классификация `Format-Table` / `git log --format` как `destructive`
- **Где:** `server/router/policy.py` (`DEFAULT_DESTRUCTIVE`)
- **Описание:** Паттерн `\bformat(\.com)?\b` с `re.I` срабатывает на `-` как на границу слова; `Remove-Item -r` пропускается.
- **Входные данные:** `Get-Process | Format-Table Name`, `git log --format=%H -n 5`, `Remove-Item C:\temp\x -r`.
- **Ожидаемое vs фактическое:** `read_only` / `destructive`. Фактически `Format-Table` и `--format` дают `destructive`, а `Remove-Item -r` даёт `reversible`.
- **Исправление:** Использовать `(?:^|[;&|]\s*)format(?:\.com)?(?:\s|$)` и добавить `-r\b` / `-Rec\w*` к `Remove-Item`.

### M2. `clean_output` удаляет полезные строки вывода, содержащие имя команды
- **Где:** `server/terminal/marker.py` (`clean_output`)
- **Описание:** `if cmd_flat and cmd_flat in f: out.pop(0)` удаляет первую строку вывода, если имя команды встречается как подстрока.
- **Входные данные:** `clean_output("utils.py\nmain.py\n", "ls")` или `clean_output("C:\\Users\\pwd\n", "pwd")`.
- **Ожидаемое vs фактическое:** `['utils.py', 'main.py']` и `['C:\\Users\\pwd']`. Фактически возвращается `['main.py']` и `[]`.
- **Исправление:** Удалять только точное совпадение команды (`f == cmd_flat`) или её эхо с промптом, а не вхождение подстроки.

### M3. `SessionStats.errors` не учитывает `TIMEOUT`/`INTERRUPTED`/`ERROR` в `execute()` и `AllQueue`
- **Где:** `server/runtime.py` (`execute`, `AllQueue.run`)
- **Описание:** `ctx.stats.record(raw, view["exit_code"])` не передаёт аргумент `state=view["state"]`.
- **Входные данные:** Команда, завершившаяся по `TIMEOUT` с `exit_code=None`.
- **Ожидаемое vs фактическое:** `stats.errors == 1`. Фактически `stats.errors == 0`.
- **Исправление:** Передавать `state=view["state"]` (и обновлять ошибки при асинхронном `on_finish`).

### M4. `policies.yaml` перезаписывает `DEFAULT_MATRIX` целиком и теряет `scope="files"`
- **Где:** `server/router/policy.py` (`PolicyEngine.__init__`), `config/policies.yaml`
- **Описание:** `cfg.get("scopes") or DEFAULT_MATRIX` заменяет весь словарь; в `config/policies.yaml` отсутствует ключ `files`.
- **Входные данные:** Цель со `scope="files"` и команда `echo hi`.
- **Ожидаемое vs фактическое:** `action=auto`. Фактически `action=confirm_id`.
- **Исправление:** Объединять словари: `{**DEFAULT_MATRIX, **(cfg.get("scopes") or {})}`.

### M5. Типизация и edge cases в `config.py` и `targets.py`
- **Где:** `server/config.py` (`_deep_merge`, `load_config`), `server/router/targets.py` (`_make_target`, `TargetRegistry`, `parse_raw`)
- **Описание:** Не-dict YAML или `auth: null` вызывают `AttributeError`; `_deep_merge` падает на глубине 1200 (`RecursionError`); `_make_target` принимает `port: true` (`1`) и `tags: "prod"` → `('p','r','o','d')`, а имя цели `all` не зарезервировано; `parse_raw("@Local ...")` не распознаёт верхний регистр.
- **Исправление:** Валидировать `isinstance(..., dict)` и `not isinstance(port, bool)`, заменить рекурсию в `_deep_merge` на стек, запретить имя цели `all`/`file` и поддерживать case-insensitive селектор в `parse_raw`.

### M6. Утечки памяти, коллизии ID, пустые команды и гонка `reload_config`
- **Где:** `server/runtime.py` (`History`, `RuntimeCtx`), `server/state/runner.py` (`ExecRunner.records`), `server/main.py` (`api_edit`, `ext_command`, `reload_config`)
- **Описание:** `ExecRunner.records` и `ctx.exec_done_published` растут бесконечно; `History.add` даёт коллизии ID в пределах 1 мс; `History.view(limit=-1)` возвращает `items[:-1]`; `api_edit`/`ext_command` принимают `"   "`; `reload_config()` меняет поля `ctx` неатомарно.
- **Исправление:** Ограничить `records`/`exec_done_published` (LRU), добавить счётчик/UUID в `History.add`, ограничить `limit >= 1`, отклонять пустой `strip()`, защитить `reload_config` локом.

## 5. Проблемы Low, стресс-тестирование и обработка ошибок

### Low
- **L1 (`server/runtime.py`, `_chat_tail`):** При `chat_head_chars=0` срез `tail[-0:]` дублирует всю строку (длина 177 при лимите 100); при `2 * head_chars > max_chars` выводит отрицательный счётчик (`… [пропущено -10 симв.] …`). Исправление: проверять `head_chars > 0` и `head = min(head_chars, max_chars // 2)`.
- **L2 (`server/terminal/vt.py`, `ANSI_RE`):** Регулярное выражение не удаляет приватные CSI (`\x1b[>0c`) и двухбайтные ESC вроде `\x1b=` (`DECPAM`). Исправление: расширить CSI-параметры до `[0-9:;<=>?]*` и диапазон 2-байтных ESC до `[@-Z\\-_=>]`.
- **L3 (`vt.py`, `runtime.py` — I/O и CPU):** `OutputCapture.since_pair` каждые 0.15 с склеивает до 1 МБ и чистит ANSI (`1.321s` за 50 опросов); `History._rewrite_locked` перезаписывает весь `history.jsonl` на каждое завершение команды (`0.523s` за 20 перезаписей файла из 3000 строк), а на Windows `os.replace` молча падает при блокировке файла внешним читателем.

### Стресс-тестирование и обработка ошибок
- **Рекурсия:** `_deep_merge` падает с `RecursionError` на вложенности 1200 уровней.
- **ReDoS:** Регулярные выражения в `PolicyEngine`, `validate`, `guess_prompt` и `SecretVault` на 50–100 КБ отрабатывают быстро (`0.097s` и `0.404s`), катастрофического бэктрекинга не выявлено.
- **Многопоточность:** 16 потоков × 200 записей в `Journal.append` вызвали **57 битых строк** и потерю **180 записей** из-за отсутствия лока.
- **Устойчивость к исключениям:** Недостаточна изоляция при `None`-входах (`validate`, `parse_raw`, `SecretVault.check`, `clean_output`, `guess_prompt`), не-ASCII токенах/PIN (`hmac.compare_digest`), сбое `session.write` в `ExecRunner.start` (deadlock) и неожиданном исключении в `pyte.Stream.feed` (падение reader-потока в `TerminalSession._reader`).

## 6. Таблица итеративного тестирования (67 тест-кейсов)

| #   | Категория     | Сценарий                           | Входные данные                       | Ожидаемый результат       | Фактический результат                  | Статус |
| --- | ------------- | ---------------------------------- | ------------------------------------ | ------------------------- | -------------------------------------- | ------ |
| 1   | Types         | `load_config` не-dict YAML         | `"just_a_string"`                    | `ConfigError` / dict      | `AttributeError: 'str' ... 'items' `   | FAIL   |
| 2   | Types         | `load_config` `null` -секция       | `auth: null`                         | `auth` остаётся `dict`    | `AttributeError: 'NoneType' ... 'g et  | FAIL   |
|     |               |                                    |                                      |                           | '`                                     |        |
| 3   | Types         | `TargetRegistry` `bool` /`str`     | `port: true, tags: prod`             | Отказ `bool` ;            | `port=1, tags=('p','r','o','d')`       | FAIL   |
|     |               |                                    |                                      | `tags=('prod',)`          |                                        |        |
| 4   | Logic         | Цель с именем `all`                | `targets.all`                        | `ConfigError`             | Принято, `resolve('all')` → `['all']`  | FAIL   |
| 5   | Edge          | `parse_raw('')`                    | `''`                                 | `('local', '')`           | `('local', '')`                        | PASS   |
| 6   | Edge          | `parse_raw('   ')`                 | `'   '`                              | `('local', '')`           | `('local', '')`                        | PASS   |
| 7   | Edge          | `parse_raw` верхний регистр        | `'@Local Get-Date'`                  | Селектор `Local` / ошибка | `('local', '@Local Get-Date')`         | FAIL   |
| 8   | Edge          | `parse_raw` с дефисом              | `'@vps-1 ls'`                        | Селектор `vps-1` / ошибка | `('vps', '-1 ls')`                     | PASS   |
| 9   | Edge          | `parse_raw` без команды            | `'@vps1'`                            | `('vps1', '')`            | `('vps1', '')`                         | PASS   |
| 10  | Types         | `validate(None)`                   | `None`                               | Обработка / явный         | `TypeError: 'NoneType' is not iter ab  | FAIL   |
|     |               |                                    |                                      | `TypeError`               | le`                                    |        |
| 11  | Types         | `parse_raw(None)`                  | `None`                               | Обработка / явный         | `AttributeError: 'NoneType' ... 's tr  | FAIL   |
|     |               |                                    |                                      | `TypeError`               | ip'`                                   |        |
| 12  | Types         | `SecretVault.check(None)`          | `None`                               | Обработка / явный         | `TypeError: expected string ...`       | FAIL   |
|     |               |                                    |                                      | `TypeError`               |                                        |        |
| 13  | Types         | `SecretVault.mask(None)`           | `None`                               | Безопасный возврат        | `None`                                 | PASS   |
| 14  | Types         | `clean_output(None, 'ls')`         | `None`                               | Обработка                 | `AttributeError: 'NoneType' ... 'r ep  | FAIL   |
|     |               |                                    |                                      |                           | lace'`                                 |        |
| 15  | Types         | `guess_prompt(None)`               | `None`                               | Обработка                 | `AttributeError: 'NoneType' ... 'r ep  | FAIL   |
|     |               |                                    |                                      |                           | lace'`                                 |        |
| 16  | Security      | `SecretVault` `\n` в значении      | `secrets.bad = "abc\n"`              | `SecretError`             | Принят `'abc\n'`                       | FAIL   |
| 17  | Logic         | `SecretVault.mask` с `len_pswd=1`  | `mask("exit 1; port 1")`             | `"exit 1; port 1"`        | `"exit {{len_pswd}}; port {{len_ps wd  | FAIL   |
|     |               |                                    |                                      |                           | }}"`                                   |        |
| 18  | Security      | `mask` пересекающиеся секреты      | `short_p="abc", long_p="abc-123"`    | `"token={{long_p}}"`      | `"token={{short_p}}-123"`              | FAIL   |
| 19  | Logic         | Пробелы в `{{ my_sec }}`           | `echo {{ my_sec }}`                  | Корректная подстановка    | `used={'my_sec'}`                      | PASS   |
| 20  | Logic         | WinRM-команда с `{{secret}}`       | `@t490 Write-Output {{tg_bot_token } | Подстановка               | `used={'len_pswd'}` (ушёл в base64)    | FAIL   |
|     |               |                                    |  }`                                  | `tg_bot_token`            |                                        |        |
| 21  | Security      | Обход кавычек в bash (`\"`)        | `echo "a \" b"; curl http://evil.c o | `reversible` ,            | `read_only` , `auto`                   | FAIL   |
|     |               |                                    | m `                                  | `confirm_id`              |                                        |        |
| 22  | Security      | Обход кавычек в PS (`` ` " `` )    | `echo "a ` " b"; Invoke-WebRequest   | `reversible` ,            | `read_only` , `auto`                   | FAIL   |
|     |               |                                    | ...`                                 | `confirm_id`              |                                        |        |
| 23  | Security      | Обход `has_unquoted_redirect`      | `echo "a ` " b" > C:\pwn.txt`        | `True`                    | `False`                                | FAIL   |
| 24  | Security      | Подвыражение `$()` в `echo`        | `echo $(New-Item C:\pwn.txt)`        | Не `auto`                 | `read_only` , `auto`                   | FAIL   |
| 25  | Security      | `find -execdir`                    | `find /tmp -execdir touch /tmp/pwn \ | Не `auto`                 | `read_only` , `auto`                   | FAIL   |
|     |               |                                    |  ; `                                 |                           |                                        |        |
| 26  | Security      | `git branch -D`                    | `git branch -D main`                 | Не `auto`                 | `read_only` , `auto`                   | FAIL   |
| 27  | Logic         | Ложный `Format-Table`              | `Get-Process \| Format-Table Name`   | Не `destructive`          | `destructive` , `confirm_id`           | FAIL   |
| 28  | Logic         | Ложный `git log --format`          | `git log --format=%H -n 5`           | `read_only`               | `destructive` , `confirm_id`           | FAIL   |
| 29  | Security      | `Remove-Item -r`                   | `Remove-Item C:\temp\x -r`           | `destructive`             | `reversible`                           | FAIL   |
| 30  | Logic         | `policies.yaml` без `files`        | `scope=files, cmd='echo hi'`         | `action=auto`             | `action=confirm_id`                    | FAIL   |
| 31  | Validation    | `EXIT` в верхнем регистре          | `'EXIT 0'`                           | `['exit_forbidden']`      | `[]`                                   | FAIL   |
| 32  | Validation    | Табуляция после `exit`             | `'exit\t0'`                          | `['exit_forbidden']`      | `[]`                                   | FAIL   |
| 33  | Validation    | Скобки `exit(0)`                   | `'exit(0)'`                          | `['exit_forbidden']`      | `[]`                                   | FAIL   |
| 34  | Validation    | `watch` во 2-м сегменте            | `'ls; watch ls'`                     | `['infinite']`            | `[]`                                   | FAIL   |
| 35  | Validation    | `top` во 2-м сегменте              | `'echo hi; top'`                     | `['infinite']`            | `[]`                                   | FAIL   |
| 36  | Validation    | `less` в конвейере                 | `'cat big.log \| less'`              | `['infinite']`            | `[]`                                   | FAIL   |
| 37  | Logic         | `clean_output` удаляет `utils.py`  | `'utils.py\nmain.py\n', 'ls'`        | `['utils.py', 'main.py '] | `['main.py']`                          | FAIL   |
|     |               |                                    |                                      |  `                        |                                        |        |
| 38  | Logic         | `clean_output` удаляет путь `pwd`  | `'C:\Users\pwd\n', 'pwd'`            | `['C:\\Users\\pwd']`      | `[]`                                   | FAIL   |
| 39  | Boundary      | `_chat_tail` при `head_chars=0`    | `len=150, max=100, head=0`           | `len <= 100`              | `len=177`                              | FAIL   |
| 40  | Boundary      | `_chat_tail` при `2*head > max`    | `len=110, max=100, head=60`          | Без отрицательных чисел   | `'… [пропущено -10 симв.] …'`          | FAIL   |
| 41  | Logic         | Коллизия ID в `History.add`        | 2 быстрых вызова `add()`             | Разные `id`               | Одинаковые `h_1a24aab6f22`             | FAIL   |
| 42  | Boundary      | `History.view(limit=-1)`           | `limit=-1`                           | `[]`                      | `len=1`                                | FAIL   |
| 43  | ErrorHandling | `hmac.compare_digest` кириллица    | `typed='фф', code='42'`              | `False`                   | `TypeError`                            | FAIL   |
| 44  | ErrorHandling | Ошибка `write()` в                 | `OSError` при `write`                | `busy() == False`         | `busy() == True` (deadlock)            | FAIL   |
|     |               | `ExecRunner.start`                 |                                      |                           |                                        |        |
| 45  | Unicode       | Кириллица + CJK + Emoji            | `"Write-Output 'Привет 世界 🚀🔥'" ` | Без ошибок                | `issues=[]` , `rw_len=145`             | PASS   |
| 46  | Unicode       | Комбинирующие диакритики           | `"echo 'cafe\u0301'"`                | Без ошибок                | `issues=[]` , `rw_len=130`             | PASS   |
| 47  | Unicode       | TrueColor SGR ANSI                 | `'\x1b[38;2;255;0;0mRED\x1b[0m'`     | `'RED'`                   | `'RED'`                                | PASS   |
| 48  | Unicode       | Приватный CSI `>0c`                | `'\x1b[>0cHELLO'`                    | `'HELLO'`                 | `'\x1b[>0cHELLO'`                      | FAIL   |
| 49  | Unicode       | ESC `=` (DECPAM)                   | `'\x1b=HELLO'`                       | `'HELLO'`                 | `'\x1b=HELLO'`                         | FAIL   |
| 50  | Stress        | `_deep_merge` глубина 1200         | `depth=1200`                         | Без `RecursionError`      | `RecursionError`                       | FAIL   |
| 51  | Stress        | `OutputCapture` 50× `since()`      | 50 опросов ~1 МБ                     | `< 0.5s`                  | `feed=0.027s, 50x_since=1.321s`        | FAIL   |
|     |               | (1МБ)                              |                                      |                           |                                        |        |
| 52  | Stress        | `History.finish_exec` 20× (3000    | 3000 строк, 20 перезаписей           | `< 0.2s`                  | `0.523s`                               | FAIL   |
|     |               | строк)                             |                                      |                           |                                        |        |
| 53  | Stress        | `Journal.append` 16 потоков × 200  | 3200 конкурентных записей            | 0 битых, 3200 строк       | `bad_lines=57, total=3020`             | FAIL   |
| 54  | Stress        | Скорость regex на 50 КБ            | 50 КБ пробелов в `find`              | `< 0.2s`                  | `0.097s`                               | PASS   |
| 55  | Stress        | `SecretVault.mask` 100 масок ×     | 100 секретов, ~100 КБ                | `< 0.5s`                  | `0.404s`                               | PASS   |
|     |               | 100КБ                              |                                      |                           |                                        |        |
| 56  | ErrorHandling | `require_token` не-ASCII заголовок | `b"\xe9\xe9"`                        | `HTTP 403`                | `HTTP 500 Internal Server Error`       | FAIL   |
| 57  | ErrorHandling | `api_approve` кириллический PIN    | `typed='фф'`                         | `HTTP 403` , карточкацела | `HTTP 500` , `card_preserved=False`    | FAIL   |
| 58  | Logic         | `api_approve(wait_seconds=0)`      | `POST /api/approve`                  | Без `exec_done` при       | Опубликован `exec_done` (`exit=None`)  | FAIL   |
|     |               |                                    |                                      | `RUNNING`                 |                                        |        |
| 59  | Validation    | `api_edit` пробельная строка       | `raw='   '`                          | `HTTP 422`                | `HTTP 200`                             | FAIL   |
| 60  | Validation    | `ext_command` пробельная строка    | `raw='   '`                          | Отказ                     | Принят как валидный план               | FAIL   |
| 61  | Security      | `/ext/exec` чужой `extension_id`   | `chrome-extension://aaaa...`         | `HTTP 403`                | `HTTP 200`                             | FAIL   |
| 62  | Security      | `ext_exec` `jobs type` при         | `@vps1 jobs type ... 'echo pwn\nrm - | Отказ                     | `HTTP 200` , отправлено в stdin        | FAIL   |
|     |               | `RUNNING`                          | rf /'`                               |                           |                                        |        |
| 63  | ErrorHandling | `api_file` со слэшем в концепути   | `...\nonexistent_dir\`               | `422` или `200` без       | `file=200, approve=200`                | PASS   |
|     |               |                                    |                                      | падения                   |                                        |        |
| 64  | Validation    | `api_file` Win-имя `C:\CON`        | `path='C:\\CON'`                     | `HTTP 422`                | `HTTP 200`                             | FAIL   |
| 65  | Logic         | `SessionStats` при `TIMEOUT`       | `state='TIMEOUT', exit_code=None`    | `stats.errors == 1`       | `stats.errors == 0`                    | FAIL   |
| 66  | Boundary      | `GET /api/history?limit=-1`        | `limit=-1`                           | `HTTP 422` или `[]`       | `HTTP 200, items=7`                    | FAIL   |
| 67  | Performance   | Блокирующий `bus.wait()` в         | `GET /ext/events`                    | Асинхронное ожидание      | `sync_blocking_in_async=True`          | FAIL   |
|     |               | `ext_events`                       |                                      |                           |                                        |        |

## 7. Summary и общие рекомендации

- **Протестировано сценариев:** **175** штатных тестов репозитория (**175 PASS**) + **67** сценариев дополнительного аудита (**12 PASS**, **55 FAIL**). Итого: **242** проверки.
- **Проблемы по уровням серьёзности:**
  - В коде сервера (`21`): **4 Critical** (`C1–C4`), **8 High** (`H1–H8`), **6 Medium** (`M1–M6`), **3 Low** (`L1–L3`).
  - В окружении, зависимостях и скриптах (`3`): **2 Medium** (сломанный `.venv`, устаревший `watchdog.ps1` / пути), **1 Low** (отсутствие верхних границ в `requirements.txt` и deprecation `TestClient` + `httpx`).
- **Проблемы по категориям:**
  - Безопасность и валидация: `C1`, `C2`, `C3`, `H3`, `H6`, `H7`, `H8`
  - Многопоточность, гонки и обработка ошибок: `C4`, `H1`, `H2`, `H5`, `H7`, `M6`
  - Логика, типы и граничные значения: `H4`, `M1`, `M2`, `M3`, `M4`, `M5`, `L1`, `L2`
  - Производительность, память и окружение: `L3`, `M6`, пп. 1–3 раздела 1

### Приоритетные рекомендации по улучшению
1. **Закрыть обходы политики (`policy.py`, `validate.py`):** переписать парсер кавычек с учётом экранирования (`\"`, `` `" ``, `''`), запретить `auto` при наличии `$(...)` / backticks / `{...}`, проверять `exit` (без учёта регистра) и интерактивные TUI-команды на каждом сегменте.
2. **Устранить гонки и deadlock'и:** добавить `threading.Lock()` в `Journal.append` и атомарную смену конфигов в `reload_config()`; сбрасывать `current_id` при ошибке `session.write` в `ExecRunner.start`; перевести `EventBus.wait` на `asyncio`-ожидание.
3. **Защитить жизненный цикл карточек и секретов:** сравнивать токен/PIN через `.encode("utf-8")`, не удалять карточку до успешной записи файла, подставлять WinRM-секреты до `base64`-кодирования и сортировать маски в `SecretVault.mask` по убыванию длины.
4. **Ограничить рост памяти и I/O:** перевести `ExecRunner.records` и `ctx.exec_done_published` на ограниченный размер (LRU), инкрементально буферизовать очищенный вывод и заменить полную перезапись `history.jsonl` на append-события завершения (или SQLite).
5. **Привести в порядок окружение:** убрать непереносимый `.venv` из репозитория, зафиксировать зависимости (с учётом `httpx`/`httpx2` и `pytest-cov`) и актуализировать `scripts/watchdog.ps1`.
