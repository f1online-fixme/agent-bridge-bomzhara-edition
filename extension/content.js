/* v12: ЧЕТЫРЕ адаптера (zai/gpt/qwen/gemini), popup-переключатели адаптеров
   (выключенный адаптер — content не активен на своём домене), push-поллинг,
   FULL-автоотправка (20с), SOFT — fillInput и ждёт оператора. */
console.log("[bridge-ext] content v12", location.hostname);

const ADAPTERS = {
  "chat.z.ai": {
    name: "zai",
    lastMsg: () => [...document.querySelectorAll(".chat-assistant")].pop() || null,
    generating: () => !!document.querySelector("button.rounded-full span.size-3.rounded-xs"),	
    blocks: (el) => {
      const legacy = [...el.querySelectorAll("code")]
        .filter((c) => !c.classList.contains("codespan"))
        .map((c) => (c.textContent || "").trim());
      // текущий рендер блоков кода на z.ai — CodeMirror, без единого <code>;
      // текст строки собирается из подсвеченных <span> через textContent
      const codemirror = [...el.querySelectorAll(".cm-content")]
        .map((content) => [...content.querySelectorAll(".cm-line")]
          .map((ln) => ln.textContent || "")
          .join("\n")
          .trim());
      return [...legacy, ...codemirror].filter(Boolean);
    },
    input: () => document.querySelector("#chat-input"),
    kind: "textarea",
    send: () => {
      const ta = document.querySelector("#chat-input");
      if (!ta) return false;
      ta.focus();
      ta.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    },
  },
  "chatgpt.com": {
    name: "gpt",
    lastMsg: () => [...document.querySelectorAll('[data-message-author-role="assistant"]')].pop() || null,
    blocks: (el) => {
      const cm = [...el.querySelectorAll(".cm-content")]
        .map((c) => (c.textContent || "").trim())
        .filter(Boolean);
      if (cm.length) return cm;
      return [...el.querySelectorAll("pre code")].map((c) => (c.textContent || "").trim()).filter(Boolean);
    },
    input: () => document.querySelector("#prompt-textarea"),
    kind: "contenteditable",
    send: () => {
      const btn = document.querySelector('[data-testid="send-button"]') ||
                  document.querySelector('button[aria-label="Send prompt"]');
      if (btn && !btn.disabled) { btn.click(); return true; }
      const ta = document.querySelector("#prompt-textarea");
      if (!ta) return false;
      ta.focus();
      const ok = document.execCommand("selectAll", false, null)
              && document.execCommand("insertParagraph", false, null);
      return ok;
    },
  },
  "chat.qwen.ai": {
    name: "qwen",
    lastMsg: () => [...document.querySelectorAll(".qwen-chat-message-assistant")].pop() || null,
    blocks: (el) => {
      const out = [];
      el.querySelectorAll(".monaco-editor").forEach((m) => {
        const body = [...m.querySelectorAll(".view-line")]
          .map((l) => l.innerText)
          .join("\n")
          .replace(/\u00A0/g, " ")
          .trim();
        if (body) out.push(body);
      });
      if (!out.length) {
        [...el.querySelectorAll("code")]
          .filter((c) => !/codespan/i.test(c.className))
          .forEach((c) => { const b = (c.textContent || "").trim(); if (b) out.push(b); });
      }
      return out;
    },
    input: () => document.querySelector("textarea[class*='message-input']") || document.querySelector("textarea"),
    kind: "textarea",
    send: () => {
      const ta = document.querySelector("textarea[class*='message-input']") || document.querySelector("textarea");
      if (!ta) return false;
      ta.focus();
      ta.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    },
  },
  "gemini.google.com": {
    name: "gemini",
    lastMsg: () => [...document.querySelectorAll("model-response, response-container")].pop() || null,
    blocks: (el) => {
      const pick = (nodes) => [...nodes].map((n) => (n.textContent || "").trim()).filter(Boolean);
      // приоритет — подтверждённая реальной вёрсткой разметка команды
      let out = pick(el.querySelectorAll('[data-test-id="code-content"]'));
      if (!out.length) out = pick(el.querySelectorAll("code-block"));
      if (!out.length) {
        out = pick([...el.querySelectorAll("code")].filter((c) => !/codespan/i.test(c.className)));
      }
      return out;
    },
    input: () => document.querySelector("rich-textarea .ql-editor") ||
                 document.querySelector("rich-textarea [contenteditable='true']") ||
                 document.querySelector('[contenteditable="true"]'),
    kind: "contenteditable",
    send: () => {
      const ed = document.querySelector("rich-textarea .ql-editor") ||
                 document.querySelector('[contenteditable="true"]');
      if (!ed) return false;
      ed.focus();
      // Gemini (Quill): отправка по keydown на ql-editor (проверено консольной пробой)
      ed.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    },
  },
  "chat.deepseek.com": {
    name: "deepseek",
    lastMsg: () => [...document.querySelectorAll(".ds-markdown.ds-assistant-message-main-content")].pop() || null,
    blocks: (el) => [...el.querySelectorAll("pre")]
      .map((p) => (p.textContent || "").trim())
      .filter(Boolean),
    // непроверено — если автоотправка не сработает, пришли HTML поля ввода
    input: () => document.querySelector("textarea#chat-input") || document.querySelector("textarea"),
    kind: "textarea",
    send: () => {
      const ta = document.querySelector("textarea#chat-input") || document.querySelector("textarea");
      if (!ta) return false;
      ta.focus();
      ta.dispatchEvent(new KeyboardEvent("keydown", {
        key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true
      }));
      return true;
    },
  },  
};

const HOST = location.hostname.replace(/^www\./, "");
const ADAPTER = ADAPTERS[HOST];

if (!ADAPTER) { console.warn("[bridge-ext] домен без адаптера:", HOST); }
else {
  // ---------- проверка: адаптер включен в popup? ----------
  chrome.storage.local.get(["ad_zai", "ad_gpt", "ad_qwen", "ad_gemini", "ad_deepseek"]).then((st) => {
    const key = { "chat.z.ai": "ad_zai", "chatgpt.com": "ad_gpt",
                  "chat.qwen.ai": "ad_qwen", "gemini.google.com": "ad_gemini",
                  "chat.deepseek.com": "ad_deepseek" }[HOST];  
    if (key && st[key] === false) {
      console.log("[bridge-ext] адаптер выключен в popup — content не активен");
      return;
    }
    initBridge();
  }).catch(() => { initBridge(); });   // storage недоступен — работаем по умолчанию

  function initBridge() {
    let BRIDGE_TOKEN = "";
    function ctxAlive() {
      try { return !!chrome.runtime && !!chrome.runtime.id; } catch { return false; }
    }
    // getToken + первая синхронизация bypass-уровня:
    if (ctxAlive()) {
      chrome.runtime.sendMessage({ type: "getToken" }, (r) => {
        BRIDGE_TOKEN = (r && r.token) || "";
        syncBypassLevel();   // первая сверка после получения токена
      });
    }

    // синхронизация bypass-уровня с сервером через SW
    // (content не имеет CORS-доступа — запрос через SW; переживает F5/перезапуски)
    async function syncBypassLevel() {
      if (!ctxAlive() || !BRIDGE_TOKEN) return;   // без токена — ждём следующий тик
      try {
        const r = await new Promise((resolve) => {
          chrome.runtime.sendMessage({ type: "getBypassState" }, (x) => resolve(x));
        });
        if (r && r.active !== undefined) {
          const was = window.__BYPASS_FULL__;
          window.__BYPASS_FULL__ = r.active && r.level === "full";
          if (was !== window.__BYPASS_FULL__) {
            console.log("[bridge-ext] bypass-уровень синхронизирован:", r.level, "| FULL:", window.__BYPASS_FULL__);
          }
        }
      } catch (e) {
        console.warn("[bridge-ext] sync err:", e.message);
      }
    }

    // периодическая сверка bypass-уровня:
    setInterval(syncBypassLevel, 15000);

    function hash(s) {
      let h = 0;
      for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
      return "h" + (h >>> 0).toString(16);
    }

    function fillInput(el, text) {
      if (!el) return false;
      try {
        if (ADAPTER.kind === "textarea") {
          const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
          setter.call(el, text);
          el.dispatchEvent(new Event("input", { bubbles: true }));
          return true;
        }
        el.focus();
        const ok = document.execCommand("selectAll", false, null)
                && document.execCommand("insertText", false, text);
        el.dispatchEvent(new InputEvent("input", { bubbles: true, data: text }));
        if (ok) return true;
        console.warn("[bridge-ext] вставка не взята редактором — отчёт в консоли:\n" + text);
        return false;
      } catch (e) {
        console.warn("[bridge-ext] fillInput error:", e.message);
        return false;
      }
    }

    let lastReportText = "", lastReportTs = 0;

    function fillReport(text) {
      // прямой ответ /ext/exec и пуш exec_done несут один и тот же текст —
      // второй раз тяжёлую вставку в композер не делаем
      if (text === lastReportText && Date.now() - lastReportTs < 10000) return true;
      const ok = fillInput(ADAPTER.input(), text);
      if (ok) { lastReportText = text; lastReportTs = Date.now(); }
      return ok;
    }

    function autoSend() {
      return ADAPTER.send();
    }

    function selectorsOk() {
      return !!ADAPTER.input();
    }

    // heartbeat:
    setInterval(() => {
      if (!ctxAlive()) return;
      chrome.runtime.sendMessage({ type: "heartbeat", payload: {
        adapter: ADAPTER.name, selectors_ok: selectorsOk(), url: location.href } });
    }, 20000);

    function extractCommands(msgEl) {
      const out = [];
      const normalize = (s) => (s || "").replace(/\u00A0/g, " ").trim();
      for (const b of ADAPTER.blocks(msgEl)) {
        const body = normalize(b);
        if (body.startsWith("@file ")) continue;            // file-канал: только панель
        if (/^@[a-z0-9_]+\(/i.test(body)) continue;         // декоратор
        if (/[→←✓✗⚠]/.test(body)) continue;
        if (/;\s*$/.test(body)) continue;
        if (body.length > 8000) continue;
        out.push({ kind: "cmd", body });
      }
      if (!out.length) {
        for (const ln0 of (msgEl.innerText || "").split("\n")) {
          const ln = normalize(ln0);
          if (ln.startsWith("@file ")) continue;
          if (!/^@[a-z0-9_]+\s/i.test(ln)) continue;
          if (/^@[a-z0-9_]+\(/i.test(ln)) continue;
          if (ln.length > 8000) continue;
          if (/[→←✓✗⚠]/.test(ln)) continue;
          if (/;\s*$/.test(ln)) continue;
          out.push({ kind: "cmd", body: ln });
        }
      }
      return out;
    }

    let lastHash = "", prevText = "", stableTicks = 0, busy = false;

    // ---- дедуп по ТЕЛУ команды, а не по хэшу всего текста сообщения ----
    // Раньше ключом был хэш innerText всего сообщения: любая правка уже
    // обработанного сообщения (хвост при стриминге, «Thought for…»/тулбар,
    // старое сообщение снова стало lastMsg) давала новый хэш — и тот же блок
    // уходил на исполнение повторно.
    const STABLE_TICKS = 2;          // тиков по 700мс без изменений = сообщение «устоялось»
    const COOLDOWN_MS = 30000;       // после отправки тот же блок не подхватывается 30с
    const recentCmds = new Map();    // тело команды -> время ЗАВЕРШЕНИЯ последней отправки
    let lastCmdEl = null, lastCmdBody = "";   // из какого сообщения и что ушло последним

    async function dispatchCmd(body, msgHash, retry = 0) {
      busy = true;
      recentCmds.set(body, Date.now());
      try {
        let wait = 0;
        while (!BRIDGE_TOKEN && wait < 15000 && ctxAlive()) {
          await new Promise((x) => setTimeout(x, 500)); wait += 500;
        }
        if (!ctxAlive()) return;
        let res = null;
        try {
          res = await chrome.runtime.sendMessage({
            type: "extCommand", exec: true,
            payload: { raw: body, msg_hash: msgHash, url: location.href, adapter: ADAPTER.name, wait_seconds: 45 },
          });
        } catch (e) {
          console.error("[bridge-ext] SW недоступен:", e.message);
          if (/Receiving end does not exist/i.test(e.message || "")) {
            // до воркера не дошло — команда точно не исполнялась, повтор безопасен
            lastHash = "";
            recentCmds.delete(body); lastCmdEl = null;
            fillInput(ADAPTER.input(), "[bridge] ✗ SW не ответил: " + e.message);
          } else {
            // порт закрыт по пути (например, воркер остановлен на долгой команде):
            // команда могла исполниться — повторно НЕ шлём, результат придёт событием
            console.warn("[bridge-ext] ответ потерян, повтор не делаю");
          }
          return;
        }
        if (!res) {
          // пустой ответ: исход неизвестен — повторно не шлём (риск двойного исполнения)
          console.warn("[bridge-ext] SW вернул пусто — повтор не делаю, жду событие");
          return;
        }
        if (res.duplicate) {
          retry = (retry || 0) + 1;
          if (retry <= 3) {
            console.log("[bridge-ext] дубль — осознанный повтор #" + retry);
            return await dispatchCmd(body, msgHash + "|r" + retry, retry);
          }
          console.warn("[bridge-ext] повторы исчерпаны");
          return;
        }
        console.log("[bridge-ext] ответ:", res);
        if (res.ok === false) { recentCmds.delete(body); lastCmdEl = null; }   // не исполнялось (пауза/занят/отклонено)
        if (res.reply_text) fillReport(res.reply_text);
      } finally {
        if (recentCmds.has(body)) recentCmds.set(body, Date.now());   // окно считаем от завершения
        busy = false;
      }
    }

    setInterval(() => {
      if (busy || !ADAPTER) return;
      if (ADAPTER.generating && ADAPTER.generating()) { stableTicks = 0; return; }  // сайт сам говорит «ещё печатает»
      const msg = ADAPTER.lastMsg();
      if (!msg) return;
      const t = msg.innerText || "";
      stableTicks = (t === prevText) ? stableTicks + 1 : 0;
      prevText = t;
      if (stableTicks < STABLE_TICKS) return;
      const h = hash(t);
      if (h === lastHash) return;
      lastHash = h;
      const blocks = extractCommands(msg);
      if (!blocks.length) return;
      if (blocks.length > 1) console.warn("[bridge-ext] несколько блоков, отправляю последний");
      const body = blocks[blocks.length - 1].body;

      const prevTs = recentCmds.get(body);
      const sameMsg = (msg === lastCmdEl && body === lastCmdBody);
      if (sameMsg || (prevTs && Date.now() - prevTs < COOLDOWN_MS)) {
        console.log("[bridge-ext] блок уже отработан — пропуск (" +
                    (sameMsg ? "то же сообщение" : "окно " + (COOLDOWN_MS / 1000) + "с") + ")");
        return;
      }
      lastCmdEl = msg; lastCmdBody = body;
      dispatchCmd(body, h);
    }, 700);

    /* ---- PUSH ---- */
    const seenEvents = new Set();

    function handleEvent(ev) {
      console.log("[bridge-ext] handleEvent вызван:", ev.kind, "id:", ev.id, "adapter:", ev.adapter, "| мой адаптер:", ADAPTER.name);
      if (ev.adapter && ev.adapter !== ADAPTER.name) { console.log("[bridge-ext] → чужой адаптер, молчим"); return; }
      // результат исполнения без adapter — команда/файл запущены не из чата
      // (например, из панели сервера напрямую) — ни в одну вкладку не вставляем
      const RESULT_KINDS = ["exec_done", "all_done", "file_done", "rejected"];
      if (RESULT_KINDS.includes(ev.kind) && !ev.adapter) {
        console.log("[bridge-ext] → результат без adapter (не из чата), молчим:", ev.kind);
        return;
      }
      if (seenEvents.has(ev.id)) { console.log("[bridge-ext] → дубль по seenEvents, skip"); return; }
      seenEvents.add(ev.id);
      console.log("[bridge-ext] event:", ev.kind, ev.id);

      if (ev.kind === "bypass_on") {
        window.__BYPASS_FULL__ = (ev.level === "full");
        console.log("[bridge-ext] bypass_on:", ev.level, "| FULL-автоотправка:", window.__BYPASS_FULL__);
        return;
      } else if (ev.kind === "bypass_off") {
        window.__BYPASS_FULL__ = false;
        return;
      } else if (ev.kind === "bypass_stopped") {
        window.__BYPASS_FULL__ = false;
        fillInput(ADAPTER.input(), `[bridge] ⏸ bypass остановлен: ${ev.reason || "лимит/ошибки"}`);
        return;
      }

      if (ev.kind === "exec_done") {
        const cmdShort = (ev.raw || "").replace(/^@[a-z0-9_]+\s+/i, "").replace(/\s+/g, " ").slice(0, 80);
        const report = ev.reply_text ||
          `❯ ${cmdShort}\n` +
          `exit ${ev.exit_code}\n─\n${(ev.output_tail || "(нет вывода)").trim()}`;
        const inserted = fillReport(report);
        console.log("[bridge-ext] exec_done обработан: inserted =", inserted, "| BYPASS_FULL =", window.__BYPASS_FULL__);
        if (window.__BYPASS_FULL__ && inserted) {
          console.log("[bridge-ext] FULL: авто-отправка через 20с");
          setTimeout(() => {
            if (!window.__BYPASS_FULL__) { console.log("[bridge-ext] FULL выключен — отмена"); return; }
            if (autoSend()) console.log("[bridge-ext] FULL: авто-отправка выполнена");
            else console.warn("[bridge-ext] авто-отправка не удалась — отправь Enter вручную");
          }, 20000);
        }
      } else if (ev.kind === "all_done") {
        const rows = (ev.results || []).map(r => {
          const head = `@${r.target}: ${r.error ? "ERR " + r.error : "exit " + r.exit_code}`;
          return r.tail ? `${head}\n─\n${r.tail}` : head;
        }).join("\n\n");
        fillInput(ADAPTER.input(), `[bridge] ✓ @all завершено:\n${rows}`);
      } else if (ev.kind === "file_done") {
        fillInput(ADAPTER.input(), `[bridge] ✓ файл записан: ${ev.path} (${ev.bytes} B${ev.backup ? ", бэкап " + ev.backup : ""})`);
      } else if (ev.kind === "rejected") {
        fillInput(ADAPTER.input(), `[bridge] ✗ карточка отклонена: ${ev.raw}`);
      } else if (ev.kind === "killed") {
        fillInput(ADAPTER.input(), "[bridge] ⛔ kill: мост на паузе");
        window.__BYPASS_FULL__ = false;
      }
    }

    // приёмник событий от SW (раздача через tabs.sendMessage)
    chrome.runtime.onMessage.addListener((msg) => {
      if (msg.type !== "busEvent") return;
      const ev = msg.event || {};
      console.log("[bridge-ext] onMessage получил: busEvent", ev.kind, ev.id);
      handleEvent(ev);
    });

    // ---- очистка коллекций от старых записей (иначе утечка памяти) ----
    setInterval(() => {
      if (!ctxAlive()) return;

      // 1) recentCmds: удаляем записи старше COOLDOWN_MS * 2
      const cutoff = Date.now() - COOLDOWN_MS * 2;
      for (const [body, ts] of recentCmds) {
        if (ts < cutoff) recentCmds.delete(body);
      }

      // 2) seenEvents: Set хранит порядок вставки — срезаем старейшие,
      //    не пересоздавая объект (const безопасно)
      if (seenEvents.size > 2000) {
        const toRemove = seenEvents.size - 1000;
        const it = seenEvents.values();
        for (let i = 0; i < toRemove; i++) {
          seenEvents.delete(it.next().value);
        }
      }
    }, 30000);
  } // end if ADAPTER
}