# agent-bridge — architecture

doc_version: 2.1 (четыре адаптера, bypass soft/full, SessionStats, SW-поллер с
пер-вкладочными курсорами, ревизия инфраструктуры, RouterOS-канал)
Формат: живой документ, обновляется через @file-цикл.

## 1. Назначение

Мост «LLM-чат → локальный сервер → терминалы»: модель-агностичное
управление Windows-хостом, роутерами OpenWrt и VPS-парком через
веб-чат. Политики исполнения (default-deny, тир-матрицы), пины на
мутации, полный аудит, push-обратная связь, self-edit (LLM правит
код проекта через тот же канал). Три режима доверия:
обычный / SOFT bypass / FULL bypass.

Роли: LLM — исполнитель с прямым каналом; оператор — супервизор
(пины, перезапуск сервера, STOP, финальные решения).

## 2. Адаптеры (четыре канала, мульти-адаптерная архитектура)

content.js: таблица ADAPTERS по hostname; экстракция/вставка/пуш —
адаптер-независимый код поверх таблицы селекторов. Popup-переключатели:
выключенный адаптер — content не активен на своём домене.

  chat.z.ai (zai):
    lastMsg: .chat-assistant; код: code без .codespan (CodeMirror-рендер
    непостоянен) + строковый fallback; input: #chat-input (textarea,
    native setter); вставка: textarea-путь.
  chatgpt.com (gpt):
    lastMsg: [data-message-author-role=assistant]; код: pre code;
    input: #prompt-textarea (contenteditable, execCommand insertText);
    авто-отправка: send-клик + insertParagraph (synthetic keydown
    игнорируется isTrusted-фильтром — тестируется фактически).
  chat.qwen.ai (qwen):
    lastMsg: .qwen-chat-message-assistant; код: Monaco Editor
    (.monaco-editor .view-line, склейка строк) + NBSP-нормализация
    (U+00A0 → пробел, Monaco-артефакт) + code-фолбэк без codespan;
    input: textarea[class*=message-input]; авто-отправка: synthetic
    keydown (проверено OS-клавиатурой и синтетикой).
  gemini.google.com (gemini):
    lastMsg: model-response, response-container; код: code-block
    (кастомный элемент, текст в innerText целиком) + code-фолбэк;
    input: rich-textarea .ql-editor (Quill); авто-отправка: synthetic
    keydown на ql-editor (проверено консольной пробой); send-кнопка
    Gemini — в cdk-overlay-container (вне основного DOM) — querySelector
    не находит, путь через редактор.

Правила извлечения (общие):
  - команда начинается с @цель+пробел; гард: слитная скобка после
    цели (@app(...) — декоратор-мусор) отсекается;
  - NBSP-нормализация (U+00A0 → пробел) на входе извлечения;
  - декоративные символы (стрелки/эмодзи) и хвосты-пояснения
    после ; — отсекаются (ложные команды из текста LLM);
  - @file-блоки из чата НЕ доставляются (file-канал: буфер→панель) —
    рендеры чатов недетерминированы, автодоставка файлов = анти-паттерн;
  - дедуп по innerText-хэшу сообщения; стабилизация 2 тика (стрим);
  - push-фильтр: событие с ev.adapter доставляется только своему
    адаптеру; события без adapter — широковещательные.

background.js: прокси sendMessage→fetch (content-мир не имеет CORS-
доступа к мосту); getToken; heartbeat-релей; getBypassState-релей;
SW-поллер — ЕДИНЫЙ цикл с раздачей busEvent ВСЕМ вкладкам (пер-
вкладочные курсоры в tabCursors — события не теряются при F5/соне
вкладок; events_len-ресинхрон при рестарте сервера).
popup: токен, Apply/OK (EN, utf-8 — mojibake-урок), чекбоксы
адаптеров (ad_zai/ad_gpt/ad_qwen/ad_gemini → storage → guard content),
статус сервера (health-чек при открытии).
manifest: permissions [storage, alarms]; matches: четыре домена.

## 3. Мост (server/)

main.py: /api/* + /ext/* + EventBus (push-шина) + AllQueue (@all-
очередь) + History (JSONL-история, персистентная при старте) +
SessionStats (информер) + BypassState (soft/full) + /api/term (SSE
VT-потока для xterm.js) + /api/boot (same-origin токен) +
CORSMiddleware (GET для chat.z.ai).

Порядок определений ВАЖЕН: require_token ДО первых эндпоинтов
(декораторы вычисляются при импорте); mount('/') — ПОСЛЕДНИЙ
маршрут (тест следит).

terminal/: session.py (ConPTY spawn без argv, init-инъекция с
ретраями), vt.py (OutputCapture — истина; pyte — глаза; since_pair
атомарно), wrapper.py (v3: одна строка, IEX, LASTEXITCODE=null,
EAP=Stop, nonce-маркер), marker.py (guess_prompt NEEDS_INPUT,
clean_output: префикс-проход эха), init.ps1 (UTF-8, пейджеры off,
PSReadLine OFF, BRIDGE-промпт).

router/: targets (hosts.yaml, @alias/@all/@all:tag, lookup,
quote-rewrite ssh + BatchMode/-T/keepalive опции), validate
(структурная + decorative-гард), policy (default-deny, тир-паттерны,
scope x tier матрицы, tag_overlays prod, SessionStats), secrets
(resolve в момент исполнения, mask на выходах), pipeline.

state/: runner (watcher: маркер/тишина/NEEDS_INPUT/таймауты),
store (карточки cmd/file/all, пин 4 цифры, add_back не терять),
journal (JSONL append-only).

## 4. Потоки запрос → ответ

4.1 Команда из чата (auto): блок → content (стабильность, дедуп) →
SW POST /ext/exec → plan → resolve → runner → маркер → reply →
fillInput. Пуш не нужен — ответ синхронный.

4.2 Мутация из чата: plan → confirm_id → карточка (meta.adapter =
адаптер-отправитель) → reply с пином → оператор: панель, пин →
_execute → publish(exec_done, adapter=...) → SW-поллер → content →
fillInput «✓ исполнено». Изоляция: событие видит только чат-владелец.

4.3 Панельные карточки: meta.adapter = _last_active_adapter()
(последний heartbeat-нувший) — отчёт уходит последнему активному чату.

4.4 Файл: блок → буфер → панель «Из буфера» → /api/file (sha256,
бэкап) → пин → запись → publish(file_done) → push в чат.

4.5 Дедуп ext-команд: ключ (msg_hash, окно 90с). То же сообщение
в окне = дубль; позже = осознанный повтор (новая карточка, новый пин).
Content при duplicate — retry с пересолом hash (до 3 раз).

4.6 Ручной ввод: печать в xterm → буфер 25мс → /api/type → ConPTY.
Интерактивные сессии (ssh-логин, установщики, nested-утилиты) —
ручной режим, мост только транспорт.

4.7 Аварийный контур: STOP → interrupt + clear + paused +
bypass.off + publish (killed) → 429 на всё новое → resume.

4.8 BYPASS-режимы:
  SOFT: все тир-барьеры сняты, кроме destructive и prod-целей
        (пин остаётся); отчёты ждут Enter оператора.
  FULL: полная автономия — отчёты автоматически отправляются в ленту
        через 20 сек (synthetic keydown / send-клик по адаптеру).
  Включение: панель ⚡ BYPASS → модалка (уровень, prod-галка).
  Выключение: клик по мигающему бейджу / кнопка в модалке / STOP.

## 5. Инварианты безопасности

1. default-deny: нераспознанное не может быть auto;
2. nonce-маркеры per-command, локальная генерация/печать, маскирование
   наружу;
3. обёртка v3 = одна строка (очередь ввода съедает маркеры);
4. секреты: только {{alias}} в текстах, resolve при исполнении,
   mask всюду; значения без кавычек/;/$;
5. ssh-rewrite: команда как данные (одинарные удваиваются); опции
   BatchMode/-T/ServerAlive — против висяков;
6. wsl -- без пайпов внутри; фильтрация на PS-стороне;
7. mount('/') — последний маршрут (тест);
8. .ps1 — UTF-8 c BOM; manifest — сверять permissions (потеря
   storage = каскад симптомов);
9. /ext/*: токен + Origin chrome-extension://; из content — только
   GET (CORS allowlist), POST через SW;
10. ufw enable — только после allow ssh; снапшоты перед мутациями;
11. события EventBus: курсор клиента может отстать от нового сервера
    — сверка events_len (health) и stream_len (state), ресинхрон;
12. @-цели и @-команды в тексте LLM-сообщений ЗАПРЕЩЕНЫ вне код-
    блоков (ложные команды из пояснений — трёхуровневая защита:
    content-гард + decorative-валидатор + контракт-правило);
13. /api/boot — same-origin only (chat.z.ai не вычитывает токен);
14. автономные циклы (FULL) — БЕЗ alert/confirm/prompt (блокируют
    вкладку и ломают автоматизм); уведомления — console.log/fillInput;
15. оператор — единственный арбитр остановки (SessionStats —
    информер, не ограничитель; STOP/пины — единственные барьеры).

## 6. База знаний окружения (эмпирика)

Z.ai: рендер CodeMirror (cm-*), code-элементы непостоянны; фенсы
выедаются из innerText; Thought Process внутри .chat-assistant.
ChatGPT: стабильные data-testid; contenteditable игнорирует часть
execCommand-путей — тестируется фактически; синтетический keydown
игнорируется isTrusted-фильтром, но send-клик и insertParagraph —
работают.
Qwen: блочный код = Monaco Editor (view-line), НЕ code-элемент;
Monaco рендерит пробелы как U+00A0 (NBSP) — нормализация обязательна;
inline-код = .qwen-markdown-codespan (не .codespan!).
Gemini: блочный код = кастомный code-block (innerText целиком);
композер = Quill (ql-editor) внутри rich-textarea; кнопка send в
cdk-overlay-container (вне DOM) — querySelector не находит; синтети-
ческий keydown на ql-editor — работает; черновики/перегенерация —
дедуп-скачки (учитывать в стабильности).
Chrome: offscreen API в окружении не работает → push в content;
MV3 storage теряется при потере permissions — сверять manifest;
осиротевшие content-инжекты после перезагрузки расширения —
ctxAlive() guard обязателен; фоновые вкладки троттлят таймеры
(поллинг замирает — push ждёт активной вкладки).
Windows/PowerShell: pwsh из WindowsApps-пакета не исполним (ACL MSIX)
— шим или MSI; PSReadLine в сессии выключать; ConPTY Enter=CR;
wsl -- без пайпов (EOF-зависание); wsl -l выдаёт UTF-16LE.
OpenWrt dnsmasq: nonwildcard без list interface НЕ ограничивает бинд
— обязательно list interface 'lan' (+ notinterface 'wan').
CORS/SSE: из content-мира чтение стримов кросс-origin недостоверно —
сервер-инициативные доставки через SW-прокси и JSON-эндпоинты.
pytest: basetemp вне Temp, no:cacheprovider; чтение больших файлов
через мост — хвостовыми окнами по 30 с маркерами (===R*===) или
поднятый tail_lines.
LLM-сообщения: @-цели и @-команды в тексте вне код-блоков — ложные
команды (4-й инцидент серии); трёхуровневая защита: content-гард +
decorative-валидатор + контракт-правило.

## 7. Инфраструктура (карты машин)

### vps_1 (прод-нода, Ubuntu 24.04.1)
- x-ui + xray: панель :7788 (UFW: только IP оператора), инбаунд :443,
  локальные сокеты; wireproxy: WARP-туннель (127.0.0.1:40000);
- tgbot.service (F1 Support Bot); fail2ban; UFW active
  (443/2222/8443/1935udp allow, 80 deny, 7788 — IP оператора);
- sshd: port 2222 (99-custom.conf), root+ED25519, publickey-only;
  36k брутфорс-попыток/нед — fail2ban+publickey держат; успешные
  входы только с IP оператора;
- ресурсы: 2 ГБ RAM (без swap — следить), диск 51%, аптайм стабилен;
- обновления apt: security-накопилось — плановое окно (apt upgrade;
  xray/x-ui/tgbot НЕ из apt — не пострадают; ядро → reboot в окно);
- ВАЖНО: прод. Мутации — только явное ОК оператора + снапшоты.

### tonk (боевой шлюз, OpenWrt 25.12, x86, 7.3G root + 468G data)
- podkop 0.7.21 + sing-box: outbound VLESS main-out → vps_1:443
  (ПОДТВЕРЖДЕНО трафиком: socks 192.168.88.1:2080 → IP vps_1);
- AdGuard Home: 127.0.0.1:5353, RSS 126 МБ (норма; мониторинг);
- DNS-цепочка: Client → dnsmasq(:53 LAN) → AGH(#5353) → Podkop
  (127.0.0.42) → Public. FakeIP-совместимость: v6 отключён намеренно;
- dnsmasq НЕ ограничения бинда: слушал и WAN :53 — исправлено
  (nonwildcard + interface 'lan' + notinterface wan/USB_WAN);
- Zapret v72 (remittor): установлен, работает;
- SMB4: /mnt/sdb1 468 ГБ (208 занято) — данные, не трогать;
- dropbear :22, root+ssh-rsa; логи чисты (шум: VLESS-таймауты
  единичные, dropbear-ресеты от моста);
- КАНДИДАТ НА ХАБ (hub-and-spoke): x86/64 J1900, 1.9 ГБ RAM,
  7.3G root + 468G data — ресурсы для хаба есть; альтернатива —
  Proxmox-виртуализация (отложено: миграция роутера = простой сети).

### dev_1 (AX3000T, OpenWrt 25.12)
- ssh-стенд моста: обкатаны установщики, NEEDS_INPUT, @file-деплой;
- установлено: tailscale (не авторизован), podkop-каркас (не активен),
  места на overlay 43M (тесно);
- в боевых ролях не используется.

### max_srv (Ubuntu Server, тестовая цель)
- подключена, не ревизирована детально; PATH-ограничение в
  неинтерактивных ssh-сессиях (uname not found) — полные пути или
  фикс /etc/environment.

## 8. RouterOS (MikroTik) — управление через Web/REST

RouterOS v7 имеет встроенный REST API (в одном процессе с www/www-
ssl). Это предпочтительный канал для моста: чистый JSON, без
ssh-брутфорс-шума, машиночитаемо для LLM.

Включение (на устройстве, руками или ssh):
  /ip service set www address=<LAN-подсеть>/24    (ограничить LAN!)
  /ip service set www-ssl address=... certificate=...
Рекомендация: www-ssl + ограничение по LAN; REST на WAN не открывать.

Аутентификация: HTTP Basic (admin:пароль). Пароль — алиас секрета
({{mt_psw}}), не в чате.

Инспекции (read_only, через @local curl, -k для self-signed):
  @local curl -sk -u admin:{{mt_psw}} https://IP/rest/system/resource
  @local curl -sk -u admin:{{mt_psw}} https://IP/rest/interface
  @local curl -sk -u admin:{{mt_psw}} https://IP/rest/ip/address
  @local curl -sk -u admin:{{mt_psw}} https://IP/rest/log

Мутации (PATCH/PUT/POST/DELETE — ВСЕГДА пин, tier: system):
  отключить интерфейс:
    curl -sk -u admin:{{mt_psw}} -X PATCH
      -d '{"disabled":"true"}' https://IP/rest/interface/ether1
  создать правило firewall: POST /rest/ip/firewall/filter {...}
Именованные пути: /rest/<путь-дерева-команд> с заменой пробелов;
ID записей — .id из GET-ответа (PATCH/DELETE по нему).

Отличия от ssh-пути RouterOS:
  - нет bash: дерево путей (/interface print), нет &&-цепочек;
  - ssh-канал: одна команда RouterOS за вызов; ключи ssh-rsa
    (старые версии v6), ED25519 — только свежие v7;
  - REST предпочтителен для моста: JSON-ответы читаются LLM лучше
    текстовых print-таблиц; ssh — для команд без REST-эндпоинта.

Правила безопасности RouterOS:
  - www/www-ssl/api/api-ssl: только LAN/адресные ограничения;
  - admin: сменить имя пользователя и пароль;
  - обновления RouterOS: /system package update (планово, с бэкапом
    /system backup save и export).

## 9. Дорожная карта

Выполнено:
  Этапы 1-5.5: ConPTY-ядро; роутер политик; панель; адаптеры
  zai+gpt+qwen; push (SW-поллер с раздачей); History (персистентная);
  self-edit; ревизии vps_1/tonk/dev_1; contract v1.4;
  B-спринт: bypass soft/full, FULL-автономия (авто-Enter), лимитатор;
  Надёжность: watchdog (планировщик 5 мин + при входе), PID-файл,
  popup-статус сервера;
  Адаптеры: Qwen (Monaco+NBSP), Gemini (code-block+Quill) — четыре
  канала;
  Рефактор: CircuitBreaker → SessionStats информер.

Дальше (спринты):
  Документация: architecture v2.1 (этот файл) + contract v1.4 финал.
  Надёжность: дистрибуция расширения (Web Store unlisted или
  CRX+реестр через localhost-сервер); дедуп-тройня (проверка);
  калибровка policy; adapter в all_done.
  Расширение: ssh-@file; WinRM-цель; gsudo/system-tier; @all из чата;
  адаптеры DeepSeek/другие.
  Глубина: ledger снапшотов с rollback; интеграционные тесты.
  Хаб-архитектура (hub-and-spoke): хаб на tonk, агенты на компах
  оператора (ConPTY-реле через WebSocket) — после стабилизации.

## 10. Режим работы с LLM

Источник истины для LLM — НЕ память контекста, а git и файлы на
диске. Протокол «ЧИТАЮ → СВЕРЯЮ → МЕНЯЮ → ВЕРИФИЦИРУЮ»:
  1. Перед правкой файла — прочитать фактическое состояние
     (через мост: Get-Content / Select-String / git show);
  2. Сверить с представлением; если разошлось — СТРОПУЮ свой канон,
     строю по факту;
  3. Правка — @file-каналом (буфер → панель → пин);
  4. Верификация — line count + якоря + ast/node --check;
  5. Только после зелёной петли — следующий шаг.

Чек-лист выдачи канона (обязательный):
  1. Импорты/зависимости — все упомянутые имена объявлены;
  2. Функции — вызовы и определения в одном пакете;
  3. Поля классов — Select-String после вычистки;
  4. Хвост файла — старт-блок на месте;
  5. Id HTML ↔ JS — соответствие;
  6. Непересечение пунктов пакета (инверсный тест);
  7. Якоря для контроля применения — в конце канона.

Правила формата LLM-сообщений:
  - @-цели и @-команды — ТОЛЬКО в код-блоках (текст-упоминания —
    ложные команды, 4-й инцидент серии);
  - ОДИН блок на сообщение (два блока = второй игнорируется);
  - Декоративные символы (стрелки/эмодзи) в блоках — запрещены
    (content-гард отсекает).