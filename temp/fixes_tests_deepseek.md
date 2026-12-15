# agent-bridge — правки: test_p0_hardening, DeepSeek, Windows-пути в тестах

Проверено на копии вашего проекта (Linux, `pywinpty` заменён заглушкой): **339 passed, 3 skipped, 0 failed** (раньше: ошибка сбора + 8 падений). `node --check extension/content.js` проходит. В живом Chrome селектор DeepSeek я проверить не мог.
Формат: `папка\файл - цель - заменить на`. Файлы у вас с CRLF — сохраняйте.

## 1. `tests\test_p0_hardening.py` - файл целиком - заменить на `publish/tests/test_p0_hardening.py`
Причина падения: тест импортировал `_hardgate_reason` из `server.router.policy`. В вашей реализации такой функции нет: синтаксические обходы ловятся guard-ами из `server\router\syntax.py` (правило `guard:shell_syntax`), а `hardgate:` остался только у `sensitive_path`. Весь модуль не собирался, и `pytest` останавливался целиком. Остальные тесты файла (секреты, jobs, boot, VT, approve, /api/exec) уже соответствовали коду и не менялись. Переписан блок «policy»: тесты теперь проверяют `tier`/`action`/`rule` через `PolicyEngine.classify` и напрямую функции `syntax.*`.

## 2. `tests\test_hydrogen_high.py` - два теста с путями `C:\...` - заменить на
Причина: `_ABS_PATH_RE` в `server\runtime.py` принимает только пути `C:\` или `C:/`, поэтому на Linux/macOS (например, в GitHub Actions на ubuntu) `tmp_path` не проходит проверку. Это не дефект кода (проект Windows-only), а тесты нужно помечать. В начало импортов добавить `import sys`, затем:
```python
@pytest.mark.skipif(sys.platform != "win32", reason="пути вида C:\\... проверяются только на Windows")
def test_create_file_approval_accepts_normal_absolute(ctx_env, tmp_path):
    path = tmp_path / "ok.txt"

    ap = _create_file_approval(str(path), "hello")

    assert ap.kind == "file"
    assert ap.meta["path"] == str(path)
```
```python
@pytest.mark.skipif(sys.platform != "win32", reason="пути вида C:\\... проверяются только на Windows")
def test_approve_file_write_error_returns_card(ctx_env, tmp_path, monkeypatch):
    def broken_replace(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("server.runtime.os.replace", broken_replace)
    path = tmp_path / "out.txt"
    ap = _create_file_approval(str(path), "data")

    r = ctx_env.client.post("/api/approve",
                            json={"id": ap.id, "typed": ap.code},
                            headers=HEADERS)

    assert r.status_code == 500
    assert ctx.approvals.get(ap.id) is not None
```

## 3. Почему падал `test_deepseek_adapter`
Адаптер не изменился, он **старше тестов**. Тесты описывают функцию, которой нет в `content.js` v18.4 (от 4 ноября) и `adapters.json`: у DeepSeek не было ни `generating` (признак «идёт генерация»: кнопка Stop), ни `done` (положительный признак «ответ дописан»: видимая стрелка Send). У Z.ai `generating` уже был, поэтому там тест проходит. Следствие для пользователя: у DeepSeek текст не считался нестабильным во время генерации, и пауза в стриме могла отправить в мост обрезанную команду. Ниже реализация того, что описывают тесты (шаги 3.1–3.6).

## 3.1 `config\adapters.json` - запись `"chat.deepseek.com"` - заменить на
```json
  "chat.deepseek.com": {
    "name": "deepseek",
    "last_msg": [".ds-markdown.ds-assistant-message-main-content"],
    "blocks": [{ "selector": "pre", "type": "text" }],
    "generating": ["div[aria-label=\"Stop\"]"],
    "done": ["div[role=\"button\"] svg path[d^=\"M8.3125 0.980206\"]"],
    "input": ["textarea#chat-input", "textarea"],
    "send": ["enter"]
  }
```

## 3.2 `extension\content.js` - `DEFAULT_ADAPTERS["chat.deepseek.com"]` - заменить на
```javascript
  "chat.deepseek.com": {
    name: "deepseek",
    last_msg: [".ds-markdown.ds-assistant-message-main-content"],
    blocks: [{ selector: "pre", type: "text" }],
    generating: ["div[aria-label=\"Stop\"]"],
    done: ["div[role=\"button\"] svg path[d^=\"M8.3125 0.980206\"]"],
    input: ["textarea#chat-input", "textarea"],
    send: ["enter"]
  }
```

## 3.3 `extension\content.js` - новая функция `isVisible` - добавить перед `buildAdapter`
```javascript
function isVisible(el) {
  if (!el) return false;
  const r = el.getBoundingClientRect();
  if (r.width === 0 && r.height === 0) return false;
  const st = getComputedStyle(el);
  return st.display !== "none" && st.visibility !== "hidden" && st.opacity !== "0";
}
```

## 3.4 `extension\content.js` - `buildAdapter` - заменить на
```javascript
function buildAdapter(cfg) {
  if (!cfg) return null;
  return {
    name: cfg.name || "unknown",
    lastMsg: () => {
      for (const sel of cfg.last_msg) {
        const els = [...document.querySelectorAll(sel)];
        if (els.length) return els.pop();
      }
      return null;
    },
    allMsgs: () => {
      for (const sel of cfg.last_msg) {
        const els = [...document.querySelectorAll(sel)];
        if (els.length) return els;
      }
      return [];
    },
    blocks: (el) => {
      const out = [];
      for (const rule of cfg.blocks) {
        const nodes = [...el.querySelectorAll(rule.selector)];
        if (!nodes.length) continue;
        if (rule.type === "lines" && rule.inner) {
          nodes.forEach(n => {
            const lines = [...n.querySelectorAll(rule.inner)].map(l => l.textContent || "").join("\n").trim();
            if (lines) out.push(lines);
          });
        } else {
          nodes.forEach(n => {
            const txt = (n.textContent || "").trim();
            if (txt) out.push(txt);
          });
        }
        if (out.length) return out;
      }
      return out;
    },
    generating: () => {
      const sels = Array.isArray(cfg.generating)
        ? cfg.generating
        : (cfg.generating ? [cfg.generating] : []);
      for (const sel of sels) {
        try { if (document.querySelector(sel)) return true; } catch {}
      }
      return false;
    },
    // Положительный признак «ответ дописан» (DeepSeek: видна стрелка Send).
    // Адаптеры без done-селекторов совместимы: gate всегда открыт.
    done: () => {
      const sels = Array.isArray(cfg.done)
        ? cfg.done
        : (cfg.done ? [cfg.done] : []);
      if (!sels.length) return true;
      for (const sel of sels) {
        try {
          const els = [...document.querySelectorAll(sel)];
          if (els.some((el) => isVisible(el))) return true;
        } catch {}
      }
      return false;
    },
    input: () => {
      for (const sel of cfg.input) {
        const el = document.querySelector(sel);
        if (el) return el;
      }
      return null;
    },
    send: () => {
      for (const sel of cfg.send) {
        if (sel === "enter") continue;
        const btn = document.querySelector(sel);
        if (btn && !btn.disabled) { btn.click(); return true; }
      }
      const el = ADAPTER.input();
      if (!el) return false;
      el.focus();
      el.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    }
  };
}
```

## 3.5 `extension\content.js` - опрос чата (`setInterval`, внутри `initBridge`) - заменить на
```javascript
    setInterval(() => {
      if (busy || !ADAPTER || window.__BRIDGE_DISABLED__) return;

      // Сайт сам сообщает, что ещё печатает (Z.ai: кнопка Stop вместо Send).
      // Пока идёт генерация, текст нельзя считать стабильным: в стриме
      // бывают паузы длиннее STABLE_TICKS, из-за которых уходила обрезанная
      // команда. Ждём смены Stop → Send и только потом считаем тишину.
      if (ADAPTER.generating && ADAPTER.generating()) {
        stableTicks = 0; prevText = ""; stableSince = 0;
        return;
      }

      // Положительный признак завершения: пока его нет (стрелка Send не видна),
      // не считаем текст стабильным и ничего не отправляем.
      if (ADAPTER.done && !ADAPTER.done()) {
        stableTicks = 0; prevText = ""; stableSince = 0;
        return;
      }

      const msg = ADAPTER.lastMsg();
      if (!msg) return;
      
      const blocks = extractCommands(msg);
      if (!blocks.length) { stableTicks = 0; prevText = ""; stableSince = 0; return; }
      
      const body = blocks[blocks.length - 1].body;
      if (body === prevText) {
        stableTicks++;
      } else {
        stableTicks = 0;
        stableSince = Date.now();
      }
      prevText = body;
      if (stableTicks < STABLE_TICKS || Date.now() - stableSince < STABLE_MS) return;
      
      const h = hash(body);
      const jobs = isJobsCommand(body);
      const sameMsg = (msg === lastCmdEl && body === lastCmdBody);

      // v18.3: jobs-команды повторяются с тем же текстом (например,
      // "jobs wait cmd_xxx" несколько раз подряд). Гард lastHash здесь
      // нельзя применять: новое DOM-сообщение с тем же телом — это новый
      // запрос к серверу. От повторной отправки того же сообщения каждые
      // 700 мс защищает sameMsg.
      if (jobs) {
        if (sameMsg) return;
        console.log("[bridge-ext] jobs: новое сообщение — отправляю повторно");
      } else {
        if (h === lastHash) return;
        const prevTs = recentCmds.get(body);
        if (sameMsg || (prevTs && Date.now() - prevTs < COOLDOWN_MS)) return;
      }

      lastHash = h;
      lastCmdEl = msg; lastCmdBody = body;
      dispatchCmd(body, h);
    }, 700);
```

## 3.6 `extension\content.js` - ветка `grabLast` в `chrome.runtime.onMessage` - заменить на
```javascript
      if (msg.type === "grabLast") {
        if (window.__BRIDGE_DISABLED__) { sendResponse({ ok: false, reason: "адаптер выключен" }); return true; }
        if (busy) { sendResponse({ ok: false, reason: "терминал занят" }); return true; }
        if (ADAPTER.generating && ADAPTER.generating()) {
          sendResponse({ ok: false, reason: "модель ещё генерирует ответ — дождитесь кнопки Send" });
          return true;
        }
        if (ADAPTER.done && !ADAPTER.done()) {
          sendResponse({ ok: false, reason: "ответ ещё не завершён — дождитесь кнопки Send" });
          return true;
        }
        
        const msgs = ADAPTER.allMsgs ? ADAPTER.allMsgs() : [];
        for (let i = msgs.length - 1; i >= 0; i--) {
            const m = msgs[i];
            if (!m) continue;
            const blocks = extractCommands(m);
            if (blocks.length) {
                const body = blocks[blocks.length - 1].body;
                const h = hash(body);
                lastHash = h; lastCmdEl = m; lastCmdBody = body; recentCmds.set(body, Date.now());
                console.log("[bridge-ext] grabLast: отправляю", body.slice(0, 80));
                dispatchCmd(body, h);
                sendResponse({ ok: true, body });
                return true;
            }
        }
        
        sendResponse({ ok: false, reason: "команда не найдена (убедитесь, что блок начинается с @цели)" });
        return true;
      }
```

Заодно в шапке файла версия поднята до v18.5 (`console.log("[bridge-ext] content v18.5", …)`).

**Что проверить руками:** селектор `div[role="button"] svg path[d^="M8.3125 0.980206"]` я составил из константы `SEND_ARROW` в вашем тесте. Откройте chat.deepseek.com, в консоли выполните `document.querySelectorAll('div[role="button"] svg path[d^="M8.3125 0.980206"]').length`: пока идёт генерация должно быть 0 (или элемент скрыт), после ответа — 1. Если DeepSeek поменял разметку кнопки, правится только строка `done` в `adapters.json`.
