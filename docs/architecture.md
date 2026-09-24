@file C:\my-projects\agent-bridge\docs\architecture.md
# agent-bridge — architecture

doc_version: 2.0 (мульти-адаптеры, SW-поллинг push, ревизия инфраструктуры)
Формат: живой документ, обновляется через @file-цикл.

## 1. Назначение

Мост «LLM-чат → локальный сервер → терминал»: модель-агностичное
управление Windows-хостом, роутерами OpenWrt и VPS-парком через
веб-чат. Политики исполнения (default-deny, тир-матрицы), пины на
мутации, полный аудит, push-обратная связь, self-edit (LLM правит
код проекта через тот же канал).

Роли: LLM — исполнитель с прямым каналом; оператор — супервизор
(пины, перезапуск сервера, STOP, финальные решения).

## 2. Адаптеры (мульти-адаптерная архитектура)

content.js: таблица ADAPTERS по hostname; экстракция/вставка/пуш —
адаптер-независимый код поверх таблицы селекторов.

  chat.z.ai (zai):
    lastMsg: .chat-assistant; код: code без .codespan (CodeMirror-рендер
    непостоянен) + строковый fallback; input: #chat-input (textarea,
    native setter); вставка: textarea-путь.
  chatgpt.com (gpt):
    lastMsg: [data-message-author-role=assistant]; код: pre code;
    input: #prompt-textarea (contenteditable, execCommand insertText);
    кнопки send/stop: data-testid (не используются — Enter оператора).

Правила извлечения (общие):
  - команда начинается с @цель+пробел; гард: слитная скобка после
    цели (@app(...) — декоратор-мусор) отсекается;
  - @file-блоки из чата НЕ доставляются (file-канал: буфер→панель) —
    рендеры чатов недетерминированы, автодоставка файлов = анти-паттерн;
  - дедуп по innerText-хэшу сообщения; стабилизация 2 тика (стрим);
  - push-фильтр: событие с ev.adapter доставляется только своему
    адаптеру; события без adapter — широковещательные.

background.js: прокси sendMessage→fetch (content-мир не имеет CORS-
доступа к мосту); getToken; heartbeat-релей; pollEvents-релей.
popup: токен, Apply/OK (EN, utf-8 — mojibake-урок).
manifest: permissions [storage]; matches: chat.z.ai + chatgpt.com.

## 3. Мост (server/)

main.py: /api/* + /ext/* + EventBus (push-шина) + AllQueue (@all-
очередь) + History (JSONL-история для панели) + /api/term (SSE VT-
потока для xterm.js) + CORSMiddleware (GET /ext/* для chat.z.ai).

Порядок определений ВАЖЕН: require_token ДО первых эндпоинтов
(декораторы вычисляются при импорте); mount('/') — ПОСЛЕДНИЙ
маршрут (тест следит).

terminal/: session.py (ConPTY spawn без argv, init-инъекция с
ретраями), vt.py (OutputCapture — истина; pyte — глаза; since_pair
атомарно), wrapper.py (v3: одна строка, IEX, LASTEXITCODE=null,
EAP=Stop, nonce-маркер), marker.py (guess_prompt NEEDS_INPUT,
clean_output: префикс-проход эха), init.ps1 (UTF-8, пейджеры off,
PSReadLine OFF, BRIDGE-промпт).

router/: targets (hosts.yaml, @alias/@all/@all:tag, quote-rewrite
ssh + BatchMode/-T/keepalive опции), validate (структурная),
policy (default-deny, тир-паттерны, scope x tier матрицы,
tag_overlays prod, CircuitBreaker 10 подряд/60 час),
secrets (resolve в момент исполнения, mask на выходах), pipeline.

state/: runner (watcher: маркер/тишина/NEEDS_INPUT/таймауты),
store (карточки cmd/file/all, пин 4 цифры, add_back не терять),
journal (JSONL append-only).

## 4. Потоки запрос → ответ

4.1 Команда из чата (auto): блок → content (стабильность, дедуп) →
SW POST /ext/exec → plan → resolve → runner → маркер → reply →
fillInput. Пуш не нужен — ответ синхронный.

4.2 Мутация из чата: plan → confirm_id → карточка (meta.adapter =
адаптер-отправитель) → reply с пином → оператор: панель, пин →
_execute → publish(exec_done, adapter=...) → SSE → content →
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

4.7 Аварийный контур: STOP → interrupt + clear + paused + publish
(killed) → 429 на всё новое → resume.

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
    — сверка events_len (health) и stream_len (state), ресинхрон.

## 6. База знаний окружения (эмпирика)

Z.ai: рендер CodeMirror (cm-*), code-элементы непостоянны; фенсы
выедаются из innerText; Thought Process внутри .chat-assistant.
ChatGPT: стабильные data-testid; contenteditable игнорирует часть
execCommand-путей — тестируется фактически.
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
  единичные, dropbear-ресеты от моста).

### dev_1 (AX3000T, OpenWrt 25.12)
- ssh-стенд моста: обкатаны установщики, NEEDS_INPUT, @file-деплой;
- установлено: tailscale (не авторизован), podkop-каркас (не активен),
  места на overlay 43M (тесно);
- в боевых ролях не используется.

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
  Этапы 1-5.5: ConPTY-ядро; роутер политик; панель; адаптеры zai+gpt;
  push (SW-поллинг); History; self-edit; ревизии vps_1/tonk/dev_1;
  contract v1.2.

Дальше (спринты):
  Надёжность: watchdog авторестарта моста; дедуп-тройня (проверка);
  калибровка policy (wget/grep); adapter в all_done.
  Дистрибуция: расширение без dev mode (Web Store unlisted или
  CRX+реестр через localhost-сервер).
  Расширение: адаптеры Gemini/Qwen; ssh-@file; WinRM-цель;
  gsudo/system-tier; @all из чата.
  Глубина: ledger снапшотов с rollback; интеграционные тесты.

## 10. Режим работы с LLM
  
TODO: Спринт «GB — Git как источник истины для self-edit»:
  GB1. Репозиторий + remote (уже есть)
  GB2. Правило: ЛЮБАЯ правка файла начинается с git show/log (чтение факта)
  GB3. Правка: канон строится ПО ФАКТУ, не по памяти
  GB4. После правки: git diff → верификация → коммит
  GB5. push в облако после каждого коммита
  Результат: «память LLM» больше не источник истины —
             git всегда актуальнее контекста переписки  