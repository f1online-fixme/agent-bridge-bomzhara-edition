/* agent-bridge panel — v46
   v46: FULL без prod_ok больше не обещает автономию на prod-целях.
   v45: kill-switch — ввод в терминал заблокирован при paused.
   v44: горизонтальная прокрутка истории — длинные команды не обрезаются.
   v43: в истории видны время запуска и длительность команды.
   v42: устойчивый SSE-поток терминала — переподключение после обрыва,
   заморозки фоновой вкладки и зависшего reader. */
console.log("[bridge] app.js v46");

const $ = (s) => document.querySelector(s);
let token = "";
try { token = localStorage.getItem("bridge_token") || ""; } catch {}
let term = null;
let paused = false;
let streaming = false;
let filePathHidden = "";

// ---------- ЛОКАЛИЗАЦИЯ ----------
const i18n = {
  en: {
    "b-shell": "shell ?",
    "b-shell-ok": "shell alive",
    "b-shell-err": "shell DEAD",
    "b-ready": "ready ?",
    "b-ready-ok": "ready",
    "b-ready-warn": "init…",
    "b-busy": "free",
    "b-busy-warn": "busy",
    "b-token": "token ?",
    "b-token-ok": "token: yes ✓",
    "b-token-err": "token: no",
    "b-adapter": "adapters ?",
    "b-adapter-warn": "adapters: no signal",
    "b-adapter-ok": "adapters ",
    "b-adapter-err": "BROKEN",
    "btn-bypass": "⚡ BYPASS",
    "btn-kill": "⛔ STOP",
    "btn-resume": "▶ RESUME",
    "stats-total": "Commands> Total: ",
    "stats-err": ", Errors: ",
    "stats-rep": ", Repeats: ",
    "stats-last": ", Last command: ",
    "stats-sec": " sec.",
    "btn-stats-reset": "Reset all",
    "term-hint": "Type directly in the terminal - input goes to the live session",
    "term-hint-paused": "⏸ PAUSED — terminal input is blocked until RESUME",
    "exec-header": "Execution",
    "placeholder-cmd": "@vps_1 ufw status verbose - or - file from clipboard",
    "btn-clip": "📋 From clipboard",
    "btn-run": "✓ Execute",
    "btn-file-clear": "✕ Cancel",
    "pending-header": "Approvals",
    "empty": "empty",
    "hist-header": "History",
    "btn-hclear": "Clear",
    "placeholder-hist": "search by commands...",
    "token-header": "Bridge Token",
    "token-ok": "OK",
    "bypass-header": "⚡ BYPASS Mode",
    "bypass-desc": "All commands are executed without confirmation. Results are automatically returned to the chat dialog (FULL).",
    "bypass-soft": "SOFT — everything auto, except destructive and prod targets (card without pin)",
    "bypass-full": "FULL — full autonomy, including destructive; prod targets only with the checkbox below (isolated machines only!)",
    "bypass-prod": "I confirm: allow mutations on prod targets",
    "btn-bypass-cancel": "Cancel",
    "btn-bypass-on": "Enable",
    "btn-bypass-off": "Disable",
    "msg-empty": "empty",
    "msg-file-no-path": "file without path - paste @file from clipboard",
    "msg-clip-file-no-path": "clipboard contains @file without path",
    "msg-clip-file-no-body": "clipboard contains @file without content - nothing to send",
    "msg-clip-file": "file: {p} - 'Execute' will send card",
    "msg-clip-cmd": "command from clipboard - 'Execute'",
    "msg-clip-err": "clipboard unavailable: {e} (click on page and retry)",
    "msg-file-cancel": "file cancelled",
    "msg-file-stats": "file · {l} lines · {n} non-empty · {b} · 'Write' → card",
    "msg-server-restart": "[bridge] server restarted - new session",
    "msg-send": "waiting for card → pin in panel",
    "msg-btn-write": "✓ Write",
    "msg-btn-exec": "✓ Execute",
    "badge-pin": "pin",
    "badge-file": "file",
    "badge-edited": "edited",
    "btn-approve": "✓ Execute",
    "btn-edit": "✎ Edit",
    "btn-reject": "✗ Reject",
    "btn-save": "Save plan",
    "msg-plan-updated": "plan updated",
    "code-line": "code: ",
    "msg-backup": ", backup ",
    "msg-written": "✓ written: ",
    "sec-suffix": "s",
    "bypass-soft-note": "⚡ bypass soft — confirm with «Execute», no pin required"
  },
  ru: {
    "b-shell": "shell ?",
    "b-shell-ok": "shell жив",
    "b-shell-err": "shell УМЕР",
    "b-ready": "ready ?",
    "b-ready-ok": "ready",
    "b-ready-warn": "init…",
    "b-busy": "свободен",
    "b-busy-warn": "занят",
    "b-token": "токен ?",
    "b-token-ok": "токен: есть ✓",
    "b-token-err": "токен: нет",
    "b-adapter": "адаптеры ?",
    "b-adapter-warn": "адаптеры: нет сигнала",
    "b-adapter-ok": "адаптеры ",
    "b-adapter-err": "СЛОМАН",
    "btn-bypass": "⚡ BYPASS",
    "btn-kill": "⛔ STOP",
    "btn-resume": "▶ RESUME",
    "stats-total": "Команды> Всего: ",
    "stats-err": ", Ошибок: ",
    "stats-rep": ", Повторов: ",
    "stats-last": ", Время последней: ",
    "stats-sec": " сек.",
    "btn-stats-reset": "Обнулить всё",
    "term-hint": "Печатайте прямо в терминале — ввод уходит в живую сессию",
    "term-hint-paused": "⏸ ПАУЗА — ввод в терминал заблокирован до RESUME",
    "exec-header": "Выполнение",
    "placeholder-cmd": "@vps_1 ufw status verbose — или — файл из буфера",
    "btn-clip": "📋 Из буфера",
    "btn-run": "✓ Выполнить",
    "btn-file-clear": "✕ Отменить",
    "pending-header": "Подтверждения",
    "empty": "пусто",
    "hist-header": "История",
    "btn-hclear": "Очистить",
    "placeholder-hist": "поиск по командам...",
    "token-header": "Токен моста",
    "token-ok": "OK",
    "bypass-header": "⚡ Режим BYPASS",
    "bypass-desc": "Все команды исполняются без подтверждений. Результаты автоматически возвращаются в чат-диалог (FULL).",
    "bypass-soft": "SOFT — всё авто, кроме destructive и prod-целей (карточка без пина)",
    "bypass-full": "FULL — полная автономия, включая destructive; prod-цели — только с галкой ниже (только для изолированных машин!)",
    "bypass-prod": "Подтверждаю: разрешаю мутации на prod-целях",
    "btn-bypass-cancel": "Отмена",
    "btn-bypass-on": "Включить",
    "btn-bypass-off": "Выключить",
    "msg-empty": "пусто",
    "msg-file-no-path": "файл без пути — вставь @file из буфера",
    "msg-clip-file-no-path": "буфер содержит @file без пути",
    "msg-clip-file-no-body": "буфер содержит @file без содержимого — нечего отправлять",
    "msg-clip-file": "файл: {p} — «Выполнить» отправит карточку",
    "msg-clip-cmd": "команда из буфера — «Выполнить»",
    "msg-clip-err": "буфер недоступен: {e} (кликни по странице и повтори)",
    "msg-file-cancel": "файл отменён",
    "msg-file-stats": "файл · {l} строк · {n} непустых · {b} · «Записать» → карточка",
    "msg-server-restart": "[bridge] сервер перезапущен — новая сессия",
    "msg-send": "ждёт карточки → пин в панели",
    "msg-btn-write": "✓ Записать",
    "msg-btn-exec": "✓ Выполнить",
    "badge-pin": "пин",
    "badge-file": "файл",
    "badge-edited": "правлена",
    "btn-approve": "✓ Выполнить",
    "btn-edit": "✎ Править",
    "btn-reject": "✗ Отклонить",
    "btn-save": "Сохранить план",
    "msg-plan-updated": "план обновлён",
    "code-line": "код: ",
    "msg-backup": ", бэкап ",
    "msg-written": "✓ записан: ",
    "sec-suffix": "с",
    "bypass-soft-note": "⚡ bypass soft — подтверждение кнопкой «Выполнить», пин не требуется"
  },
  zh: {
    "b-shell": "shell ?",
    "b-shell-ok": "shell 运行中",
    "b-shell-err": "shell 已死亡",
    "b-ready": "ready ?",
    "b-ready-ok": "已就绪",
    "b-ready-warn": "初始化…",
    "b-busy": "空闲",
    "b-busy-warn": "忙碌",
    "b-token": "令牌 ?",
    "b-token-ok": "令牌: 有 ✓",
    "b-token-err": "令牌: 无",
    "b-adapter": "适配器 ?",
    "b-adapter-warn": "适配器: 无信号",
    "b-adapter-ok": "适配器 ",
    "b-adapter-err": "损坏",
    "btn-bypass": "⚡ 绕过 (BYPASS)",
    "btn-kill": "⛔ 停止",
    "btn-resume": "▶ 恢复",
    "stats-total": "命令数> 总计: ",
    "stats-err": ", 错误: ",
    "stats-rep": ", 重复: ",
    "stats-last": ", 上次命令: ",
    "stats-sec": " 秒",
    "btn-stats-reset": "重置全部",
    "term-hint": "直接在终端输入 —— 输入将发送到实时会话",
    "term-hint-paused": "⏸ 已暂停 —— 恢复前终端输入被禁用",
    "exec-header": "执行",
    "placeholder-cmd": "@vps_1 ufw status verbose —— 或 —— 来自剪贴板的文件",
    "btn-clip": "📋 来自剪贴板",
    "btn-run": "✓ 执行",
    "btn-file-clear": "✕ 取消",
    "pending-header": "审批",
    "empty": "空",
    "hist-header": "历史",
    "btn-hclear": "清除",
    "placeholder-hist": "搜索命令...",
    "token-header": "Bridge 令牌",
    "token-ok": "OK",
    "bypass-header": "⚡ BYPASS 模式",
    "bypass-desc": "所有命令无需确认即执行。结果将自动返回对话窗口 (FULL)。",
    "bypass-soft": "SOFT —— 全部自动，除破坏性和 prod 目标外（卡片无需 PIN 码）",
    "bypass-full": "FULL —— 完全自主，包括破坏性命令；prod 目标仅限勾选下方选项（仅限隔离机器！）",
    "bypass-prod": "我确认：允许对 prod 目标进行修改",
    "btn-bypass-cancel": "取消",
    "btn-bypass-on": "启用",
    "btn-bypass-off": "禁用",
    "msg-empty": "空",
    "msg-file-no-path": "文件无路径 —— 请从剪贴板粘贴 @file",
    "msg-clip-file-no-path": "剪贴板中的 @file 缺少路径",
    "msg-clip-file-no-body": "剪贴板中的 @file 缺少内容 —— 没有可发送的内容",
    "msg-clip-file": "文件: {p} —— 点击'执行'将发送卡片",
    "msg-clip-cmd": "来自剪贴板的命令 —— '执行'",
    "msg-clip-err": "剪贴板不可用: {e} (点击页面重试)",
    "msg-file-cancel": "文件已取消",
    "msg-file-stats": "文件 · {l} 行 · {n} 非空行 · {b} · '写入' → 卡片",
    "msg-server-restart": "[bridge] 服务器已重启 —— 新会话",
    "msg-send": "等待卡片 → 在面板中输入 PIN",
    "msg-btn-write": "✓ 写入",
    "msg-btn-exec": "✓ 执行",
    "badge-pin": "PIN",
    "badge-file": "文件",
    "badge-edited": "已编辑",
    "btn-approve": "✓ 执行",
    "btn-edit": "✎ 编辑",
    "btn-reject": "✗ 拒绝",
    "btn-save": "保存计划",
    "msg-plan-updated": "计划已更新",
    "code-line": "代码: ",
    "msg-backup": ", 备份 ",
    "msg-written": "✓ 已写入: ",
    "sec-suffix": "秒",
    "bypass-soft-note": "⚡ 绕过 (soft) —— 点击 «执行» 确认，无需 PIN 码"
  }
};

let currentLang = "en";
try { currentLang = localStorage.getItem("bridge_lang") || "en"; } catch {}

function t(key) {
  return (i18n[currentLang] && i18n[currentLang][key]) || i18n["en"][key] || key;
}

function applyLanguage() {
  document.documentElement.lang = currentLang;
  const langSelect = $("#lang-select");
  if (langSelect) langSelect.value = currentLang;

  document.querySelectorAll("[data-i18n]").forEach((el) => {
    el.textContent = t(el.getAttribute("data-i18n"));
  });

  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    el.placeholder = t(el.getAttribute("data-i18n-placeholder"));
  });

  if (filePathHidden) {
    $("#btn-run").textContent = t("msg-btn-write");
  } else {
    $("#btn-run").textContent = t("msg-btn-exec");
  }
}

// ---------- API ----------
async function api(method, path, body) {
  const opts = { method, headers: { "X-Bridge-Token": token } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  let data = null;
  try { data = await r.json(); } catch {}
  return { status: r.status, ok: r.ok, data };
}

// ---------- токен ----------
function setTokenBadge(state) {
  const ab = $("#b-token");
  if (!ab) return;
  if (state === "ok") badge(ab, t("b-token-ok"), "ok");
  else if (state === "none") badge(ab, t("b-token-err"), "err");
  else badge(ab, t("b-token"), "warn");
}

function showToken() {
  setTokenBadge("none");
  const ov = $("#token-overlay");
  ov.classList.remove("hidden");
  ov.style.display = "flex";
  $("#token-input").focus();
}

function hideToken() {
  const ov = $("#token-overlay");
  ov.classList.add("hidden");
  ov.style.display = "none";
  setTokenBadge("ok");
}

async function saveToken() {
  const v = $("#token-input").value.trim();
  const err = $("#token-err");
  if (!v) { err.textContent = "enter token"; err.classList.remove("hidden"); return; }
  try {
    const r = await fetch("/api/health", { headers: { "X-Bridge-Token": v } });
    if (!r.ok) { err.textContent = "token rejected (HTTP " + r.status + ")"; err.classList.remove("hidden"); return; }
  } catch (e) {
    err.textContent = "server unavailable: " + e; err.classList.remove("hidden"); return;
  }
  token = v;
  try { localStorage.setItem("bridge_token", token); } catch {}
  console.log("[bridge] token accepted, closing modal");
  hideToken();
  restartStream();
  pollState();
  fitTerminal(true, true);
}

$("#token-save").onclick = saveToken;
$("#token-input").addEventListener("keydown", (e) => { if (e.key === "Enter") saveToken(); });

// ---------- терминал ----------
let fitTimer = null, fitForce = false, pageGone = false;

// Auto-fit: считаем cols/rows по фактическому размеру #terminal и
// отправляем их на сервер, чтобы setwinsize() перестроил реальный PTY.
// Иначе xterm выглядит подогнанным, а PowerShell продолжает переносить
// строки по старой ширине (и /api/state возвращает старый размер).
function fitTerminal(syncServer = true, forceSync = false) {
  if (pageGone || document.visibilityState === "hidden") return;
  if (!term || !term.element || typeof term.resize !== "function") return;
  const box = $("#terminal");
  const screen = box && box.querySelector(".xterm-screen");
  const viewport = box && box.querySelector(".xterm-viewport");
  if (!box || !screen || !viewport) return;

  const curCols = term.cols, curRows = term.rows;
  if (!curCols || !curRows) return;

  const rect = screen.getBoundingClientRect();
  const cellW = rect.width / curCols;
  const cellH = rect.height / curRows;
  const availW = viewport.clientWidth;   // уже без вертикального скроллбара
  const availH = viewport.clientHeight;
  if (!(cellW > 0) || !(cellH > 0) || availW < 40 || availH < 30) return;

  const cols = Math.max(40, Math.min(1000, Math.floor(availW / cellW)));
  const rows = Math.max(10, Math.min(300, Math.floor(availH / cellH)));
  const changed = (cols !== curCols || rows !== curRows);
  if (changed) {
    term.resize(cols, rows);
    console.log(`[bridge] term fit ${cols}x${rows} (was ${curCols}x${curRows})`);
  }
  if (syncServer && token && (changed || forceSync)) {
    api("POST", "/api/term/resize", { cols, rows }).catch(() => {});
  }
}

function scheduleFit(forceSync = false) {
  fitForce = fitForce || forceSync;
  clearTimeout(fitTimer);
  fitTimer = setTimeout(() => {
    const force = fitForce;
    fitForce = false;
    fitTerminal(true, force);
  }, 120);
}

function initTerm() {
  if (typeof Terminal === "undefined") {
    const pre = document.createElement("pre");
    pre.id = "term-fallback";
    $("#terminal").appendChild(pre);
    term = { write: (d) => { pre.textContent = (pre.textContent + d).slice(-20000); pre.scrollTop = pre.scrollHeight; } };
    return;
  }
  term = new Terminal({
    cols: 160, rows: 40,
    fontFamily: "Consolas, monospace", fontSize: 13,
    theme: { background: "#0c0c0c" }, cursorBlink: true,
  });
  term.open($("#terminal"));
  let buf = "", t = null;
  term.onData((d) => {
    if (paused) return;
    buf += d;
    clearTimeout(t);
    t = setTimeout(async () => { const c = buf; buf = ""; await api("POST", "/api/type", { text: c, submit: false }); }, 25);
  });

  // Первый fit — после того как xterm отрисовал .xterm-screen,
  // дальше следим за изменением размера контейнера/окна.
  requestAnimationFrame(() => fitTerminal(true, true));
  if (typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => scheduleFit(false)).observe($("#terminal"));
  }
  window.addEventListener("resize", () => scheduleFit(false));
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      scheduleFit(true);
      restartStream();
    }
  });
  window.addEventListener("pagehide", () => { pageGone = true; });
  window.addEventListener("pageshow", () => {
    pageGone = false;
    scheduleFit(true);
    restartStream();
  });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => scheduleFit(true)).catch(() => {});
  }
}

let lastTermId = null;
let streamAbort = null;
let streamRetryTimer = null;
let streamGen = 0;
let streamLastActivity = 0;

function scheduleStreamReconnect(delay = 1000) {
  if (streamRetryTimer) return;
  streamRetryTimer = setTimeout(() => {
    streamRetryTimer = null;
    if (streaming) streamTerm();
  }, delay);
}

function startStream() {
  if (streaming) return;
  streaming = true;
  streamTerm();
}

// Принудительный перезапуск SSE-потока. Нужен после заморозки вкладки,
// обрыва сети или если старый reader завис: /api/term живёт 25 секунд,
// поэтому штатное переподключение идёт через done, а не через ошибку.
function restartStream() {
  if (!token) return;
  if (streamRetryTimer) {
    clearTimeout(streamRetryTimer);
    streamRetryTimer = null;
  }
  if (streamAbort) {
    try { streamAbort.abort(); } catch {}
    streamAbort = null;
  }
  streaming = true;
  streamTerm();
}

async function streamTerm() {
  if (!token) { streaming = false; return; }
  const gen = ++streamGen;
  const ctrl = new AbortController();
  streamAbort = ctrl;
  streamLastActivity = Date.now();

  const q = (lastTermId === null || lastTermId === -1) ? "?since=-1" : `?since=${lastTermId}`;
  let resp;
  try {
    resp = await fetch("/api/term" + q, {
      headers: { "X-Bridge-Token": token },
      signal: ctrl.signal,
    });
  } catch {
    if (gen === streamGen) {
      streamAbort = null;
      scheduleStreamReconnect(1500);
    }
    return;
  }

  if (gen !== streamGen) return;
  if (resp.status === 403) { streaming = false; streamAbort = null; return; }
  if (!resp.ok || !resp.body) {
    streamAbort = null;
    scheduleStreamReconnect(1500);
    return;
  }

  let reader;
  try {
    reader = resp.body.getReader();
  } catch {
    streamAbort = null;
    scheduleStreamReconnect(1500);
    return;
  }
  const dec = new TextDecoder();
  let acc = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      streamLastActivity = Date.now();
      acc += dec.decode(value, { stream: true });
      let i;
      while ((i = acc.indexOf("\n\n")) >= 0) {
        const frame = acc.slice(0, i); acc = acc.slice(i + 2);
        let id = null, data = null;
        for (const line of frame.split("\n")) {
          if (line.startsWith("id: ")) id = line.slice(4);
          else if (line.startsWith("data: ")) data = line.slice(6);
        }
        if (id !== null) {
          const parsed = parseInt(id, 10);
          if (Number.isNaN(parsed)) { lastTermId = null; break; }
          lastTermId = parsed;
        }
        if (data) { try { const ev = JSON.parse(data); if (ev.d) term.write(ev.d); } catch {} }
      }
    }
  } catch {
    // AbortError при restartStream или обрыв сети. Переподключение — в finally.
  } finally {
    if (gen === streamGen) {
      streamAbort = null;
      scheduleStreamReconnect(500);
    }
  }
}

// Watchdog: сервер шлёт ": ping" каждые 15 секунд, поэтому 45 секунд
// тишины означают, что поток мёртв (частый случай после фоновой вкладки).
setInterval(() => {
  if (!token || document.visibilityState !== "visible") return;
  if (Date.now() - streamLastActivity > 45000) {
    console.warn("[bridge] terminal stream stale — reconnect");
    restartStream();
  }
}, 5000);

// ---------- состояние ----------
function badge(el, text, cls) { el.textContent = text; el.className = "badge " + cls; }
function esc(s) { const d = document.createElement("div"); d.textContent = s ?? ""; return d.innerHTML; }

let pendingSig = "";
const typedBuf = {};

function autoGrow(el) {
  if (!el) return;
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 200) + "px";
}

const historyStore = {};

function updateAges(box) {
  const now = Date.now() / 1000;
  box.querySelectorAll(".approval").forEach((el) => {
    const c = parseFloat(el.dataset.created);
    const ageEl = el.querySelector(".age");
    if (ageEl && !isNaN(c)) ageEl.textContent = Math.max(0, Math.round(now - c)) + t("sec-suffix");
  });
}

async function pollState() {
  if (!token) return;

  const st = await api("GET", "/api/state");
  if (st.status === 403) {
    token = "";
    streaming = false;
    lastTermId = null;
    return;
  }
  if (!st.ok) return;
  setTokenBadge(token ? "ok" : "none");

  const d = st.data;
  paused = !!d.paused;
  if (term && term.options) {
    try { term.options.disableStdin = paused; } catch {}
  }
  const hint = document.querySelector('.hint[data-i18n^="term-hint"]');
  if (hint) {
    const key = paused ? "term-hint-paused" : "term-hint";
    hint.setAttribute("data-i18n", key);
    hint.textContent = t(key);
  }
  if (d.term && d.term.stream_len !== undefined && lastTermId > d.term.stream_len) {
    lastTermId = null;
    if (term && term.reset) {
      term.reset();
      term.writeln(t("msg-server-restart"));
    }
    restartStream();
  }
  // Сервер мог перезапуститься и вернуть дефолтный размер. Локальный
  // auto-fit — источник истины: пересчитываем и при необходимости
  // отправляем фактический размер обратно (forceSync).
  if (d.term && term && term.resize && (term.cols !== d.term.cols || term.rows !== d.term.rows)) {
    scheduleFit(true);
  }
  badge($("#b-shell"), d.health.shell_alive ? t("b-shell-ok") : t("b-shell-err"), d.health.shell_alive ? "ok" : "err");
  badge($("#b-ready"), d.health.ready ? t("b-ready-ok") : t("b-ready-warn"), d.health.ready ? "ok" : "warn");
  badge($("#b-busy"), d.health.busy ? (t("b-busy-warn") + " " + d.health.current) : t("b-busy"), d.health.busy ? "warn" : "ok");
  const stt = d.stats || {};
  $("#st-total").textContent = stt.total ?? 0;
  $("#st-err").textContent = stt.errors ?? 0;
  $("#st-rep").textContent = stt.repeats ?? 0;
  const lc = stt.last_command_ts;
  $("#st-last").textContent = lc ? Math.max(0, Math.round(Date.now() / 1000 - lc)) : "—";  
  badge($("#b-breaker"), `📋 ${stt.total ?? 0} | ⚠ ${stt.errors ?? 0} | ↻ ${stt.repeats ?? 0}`,
        (stt.errors ?? 0) > 5 ? "warn" : "ok");

  const bb = $("#b-bypass");
  if (bb) {
    if (d.bypass && d.bypass.active) {
      const prodTag = (d.bypass.level === "full" && d.bypass.prod_ok) ? "+prod" : "";
      badge(bb, `⚡ BYPASS ${d.bypass.level}${prodTag}`, "err");
      bb.style.animation = "blink 1s infinite";
      window._bypassState = d.bypass;
    } else {
      bb.classList.add("hidden");
      bb.style.animation = "";
      window._bypassState = { active: false, level: "off", prod_ok: false };
    }
  }

  $("#b-paused").classList.toggle("hidden", !d.paused);
  $("#btn-resume").classList.toggle("hidden", !d.paused);
  renderPending(d.pending);
  const ads = d.adapters || {};
  const ab = $("#b-adapter");
  if (ab) {
    const names = Object.keys(ads);
    if (!names.length) badge(ab, t("b-adapter-warn"), "warn");
    else {
      const parts = names.map((n) => `${n}:${ads[n].selectors_ok ? "OK" : t("b-adapter-err")}`);
      const allOk = names.every((n) => ads[n].selectors_ok);
      badge(ab, t("b-adapter-ok") + parts.join(" "), allOk ? "ok" : "err");
    }
  }
}

function renderPending(list) {
  const box = $("#approvals");
  $("#pending-count").textContent = list.length ? `(${list.length})` : "";
  const sig = JSON.stringify(list);
  if (sig === pendingSig) { updateAges(box); return; }

  const act = document.activeElement;
  const actCard = act && act.closest && act.closest(".approval");
  const saved = actCard ? {
    id: actCard.dataset.aprId,
    isTextarea: act.tagName === "TEXTAREA",
    value: act.value,
    caret: act.selectionStart,
  } : null;

  pendingSig = sig;
  box.innerHTML = "";
  if (!list.length) { box.innerHTML = `<div class="empty">${t("empty")}</div>`; return; }

  for (const p of list) {
    const buf = typedBuf[p.id] || {};
    const age = Math.max(0, Math.round(Date.now() / 1000 - p.created));
    const isFile = p.kind === "file";
    const editBlock = isFile ? "" :
      `<div class="edit-area hidden"><textarea rows="3"></textarea><button class="do-save">${t("btn-save")}</button></div>`;
    const pinRequired = p.action === "confirm_id" && !p.bypass_soft;
    const card = document.createElement("div");
    card.className = "approval " + (pinRequired ? "pin-required" : "click-only")
                   + (p.bypass_soft ? " bypass-soft" : "");
    card.dataset.aprId = p.id;
    card.dataset.created = p.created;
    
    card.innerHTML = `
      <div class="row">
        <span class="target">@${esc(p.target)}</span>
        <span class="badge act-${esc(p.action)}">${esc(p.action)}</span>
        <span class="badge tier-${esc(p.tier)}">${esc(p.tier)}</span>
        ${isFile ? `<span class="badge">${t("badge-file")}</span>` : ""}
        ${p.edited ? `<span class="badge">${t("badge-edited")}</span>` : ""}
        ${p.bypass_soft ? `<span class="badge bypass-soft" title="bypass soft">⚡ soft</span>` : ""}
        <span class="age">${age}${t("sec-suffix")}</span>
      </div>
      <div class="code-line">${t("code-line")}<span class="code">${esc(p.code)}</span></div>
      ${p.bypass_soft ? `<div class="bypass-note">${t("bypass-soft-note")}</div>` : ""}
      <pre class="cmd" title="raw command">${esc(p.raw)}</pre>
      <pre class="rewritten" title="wrapped command">${esc(p.rewritten)}</pre>
      <div class="rule">${esc(p.rule)}</div>
      <div class="row buttons">
        ${pinRequired ? `<input class="typed" maxlength="2" placeholder="${t("badge-pin")}">` : ""}	  
        <button class="primary do-approve">${t("btn-approve")}</button>
        ${isFile ? "" : `<button class="do-edit">${t("btn-edit")}</button>`}
        <button class="danger do-reject">${t("btn-reject")}</button>
      </div>
      ${editBlock}
      <div class="msg"></div>`;

    const typedEl = card.querySelector("input.typed");
    const taEl = card.querySelector(".edit-area textarea");
    if (typedEl) {
      typedEl.value = buf.typed || "";
      typedEl.addEventListener("input", (e) => {
        typedBuf[p.id] = { ...(typedBuf[p.id] || {}), typed: e.target.value };
      });
    }
    if (taEl && buf.editedRaw) taEl.value = buf.editedRaw;

    card.querySelector(".do-approve").onclick = async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true; btn.textContent = "⏳ …";
      const typed = typedEl ? typedEl.value : null;
      const r = await api("POST", "/api/approve", { id: p.id, typed, wait_seconds: 20 });
      if (r.ok && isFile) {
        $("#run-msg").textContent = t("msg-written") + r.data.written +
          " (" + r.data.bytes + " B" + (r.data.backup ? t("msg-backup") + r.data.backup : "") + ")";
      } else {
        card.querySelector(".msg").textContent =
          r.ok ? "" : ("HTTP " + r.status + ": " + JSON.stringify(r.data));
      }
      if (r.ok) delete typedBuf[p.id];
      renderHistory();
      pollState();
    };
    card.querySelector(".do-reject").onclick = async () => {
      await api("POST", "/api/reject", { id: p.id });
      delete typedBuf[p.id];
      renderHistory();
      pollState();
    };
    const eBtn = card.querySelector(".do-edit");
    if (eBtn) eBtn.onclick = () => {
      const ea = card.querySelector(".edit-area");
      ea.classList.toggle("hidden");
      taEl.value = taEl.value || p.raw;
    };
    const sBtn = card.querySelector(".do-save");
    if (sBtn) sBtn.onclick = async () => {
      const raw = taEl.value;
      typedBuf[p.id] = { ...(typedBuf[p.id] || {}), editedRaw: raw };
      const r = await api("POST", "/api/edit", { id: p.id, raw });
      card.querySelector(".msg").textContent = r.ok ? t("msg-plan-updated") : ("HTTP " + r.status + ": " + JSON.stringify(r.data));
      pollState();
    };
    box.appendChild(card);
  }

  if (saved) {
    const card = box.querySelector(`.approval[data-apr-id="${saved.id}"]`);
    const el = card && (saved.isTextarea ? card.querySelector(".edit-area textarea") : card.querySelector("input.typed"));
    if (el) {
      el.focus();
      try { el.setSelectionRange(saved.caret, saved.caret); } catch {}
    }
  }
}

// ---------- история ----------
let histTimer = null;

// Chrome душит таймеры в фоновой вкладке (до 1 раза в минуту), поэтому
// при работе из чата DeepSeek история и бейджи в панели выглядели
// "замороженными". При возврате в панель обновляем их сразу.
function refreshPanelOnReturn() {
  if (document.visibilityState !== "visible") return;
  pollState();
  renderHistory();
  if (term && term.refresh) term.refresh(0, term.rows - 1);
}
document.addEventListener("visibilitychange", refreshPanelOnReturn);
window.addEventListener("focus", refreshPanelOnReturn);
window.addEventListener("pageshow", refreshPanelOnReturn);

function fmtDuration(ms) {
  if (ms === null || ms === undefined) return "";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)}s`;
  const m = Math.floor(ms / 60000);
  const s = Math.round((ms % 60000) / 1000);
  return `${m}m ${s}s`;
}

async function renderHistory() {
  const box = $("#history");
  const qEl = $("#hist-q");
  if (!box || !qEl) return;
  const q = qEl.value.trim();
  const r = await api("GET", "/api/history?q=" + encodeURIComponent(q) + "&limit=300");
  if (!r.ok) return;
  const items = r.data.items || [];
  $("#hist-count").textContent = items.length ? `(${items.length})` : "";

  let html = "";
  let lastDate = null;
  for (const x of items) {
    historyStore[x.id] = x.raw;
    const d = (x.date || "").split(" ")[0];
    if (d !== lastDate) {
      html += `<div class="hist-date">${esc(d || "no date")}</div>`;
      lastDate = d;
    }
    const tierCls = x.tier ? ` class="tier-${esc(x.tier)}"` : "";
    const startedAt = (x.started_at || "").slice(11, 19);
    const meta = [startedAt, fmtDuration(x.duration_ms)].filter(Boolean).join(" · ");
    const tip = [
      x.started_at ? `start: ${x.started_at}` : "",
      x.finished_at ? `finish: ${x.finished_at}` : "",
      x.duration_ms !== undefined && x.duration_ms !== null ? `duration: ${x.duration_ms} ms` : "",
      x.exec_id ? `exec_id: ${x.exec_id}` : "",
    ].filter(Boolean).join("\n");
    html += `<div class="recent"${tip ? ` title="${esc(tip)}"` : ""}><button class="do-replay" data-hid="${esc(x.id)}" title="Replay">↻</button> <span class="st ${esc(x.state)}">${esc(x.state)}</span> <span class="rc">${x.exit_code ?? "-"}</span>${meta ? ` <span class="hist-meta">${esc(meta)}</span>` : ""} <code${tierCls}>${esc(x.raw)}</code></div>`;
  }
  box.innerHTML = html
    ? `<div class="hist-inner">${html}</div>`
    : `<div class="empty">${t("empty")}</div>`;

  box.querySelectorAll(".do-replay").forEach((b) => {
    b.onclick = () => {
      const raw = historyStore[b.dataset.hid];
      if (!raw) return;
      $("#command-input").value = raw;
      autoGrow($("#command-input"));
      $("#command-input").focus();
    };
  });
}

// ---------- ФАЙЛ-РЕЖИМ ----------
function fmtBytes(b) {
  if (b < 1024) return b + " B";
  if (b < 1024 * 1024) return (b / 1024).toFixed(1) + " KB";
  return (b / 1024 / 1024).toFixed(2) + " MB";
}

function fileStats(content) {
  if (!content) return { lines: 0, nonEmpty: 0, bytes: 0 };
  const lines = content.split(/\r?\n/);
  if (lines.length > 1 && lines[lines.length - 1] === "") lines.pop();
  return {
    lines: lines.length,
    nonEmpty: lines.filter((l) => l.trim()).length,
    bytes: new TextEncoder().encode(content).length,
  };
}

function enterFileMode(path, content) {
  filePathHidden = path;
  $("#file-content").value = content;

  const ci = $("#command-input");
  ci.value = "@file " + path;
  ci.readOnly = true;
  ci.classList.add("file-mode");
  autoGrow(ci);

  const st = fileStats(content);
  $("#run-msg").textContent = t("msg-file-stats")
    .replace("{l}", st.lines).replace("{n}", st.nonEmpty).replace("{b}", fmtBytes(st.bytes));

  $("#btn-run").textContent = t("msg-btn-write");
  $("#file-clear").classList.remove("hidden");
}

function exitFileMode(hint) {
  filePathHidden = "";
  $("#file-content").value = "";

  const ci = $("#command-input");
  ci.value = "";
  ci.readOnly = false;
  ci.classList.remove("file-mode");
  autoGrow(ci);

  $("#btn-run").textContent = t("msg-btn-exec");
  $("#file-clear").classList.add("hidden");
  $("#run-msg").textContent = hint || "";
}

// ---------- выполнение ----------
async function runCommand() {
  const msg = $("#run-msg");
  const cmdInput = $("#command-input");
  const content = $("#file-content").value;

  if (content.trim()) {
    if (!filePathHidden) { msg.textContent = t("msg-file-no-path"); return; }
    msg.textContent = "…";
    const btnRun = $("#btn-run");
    btnRun.disabled = true;
    try {
      const r = await api("POST", "/api/file", { target: "local", path: filePathHidden, content });
      if (r.ok) {
        exitFileMode(t("msg-send"));
      } else {
        msg.textContent = "HTTP " + r.status + ": " + JSON.stringify(r.data);
      }
    } finally {
      btnRun.disabled = false;
    }
    pollState();
    return;
  }

  const raw = cmdInput.value.trim();
  if (!raw) { msg.textContent = t("msg-empty"); return; }
  msg.textContent = "…";
  const r = await api("POST", "/api/exec", { raw, wait_seconds: 15 });
  msg.textContent = r.ok ? "" : ("HTTP " + r.status + ": " + JSON.stringify(r.data));
  if (r.ok) {
    cmdInput.value = "";
    autoGrow(cmdInput);
  }
  renderHistory();
  pollState();
}

$("#btn-run").onclick = runCommand;

$("#command-input").addEventListener("input", () => {
  autoGrow($("#command-input"));
});

$("#command-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !$("#command-input").readOnly) {
    e.preventDefault();
    runCommand();
  }
});

$("#btn-clip").onclick = async () => {
  const msg = $("#run-msg");
  try {
    const text = await navigator.clipboard.readText();
    const trimmed = text.trim();

    if (/^@file\b/i.test(trimmed)) {
      const lines = trimmed.split(/\r?\n/);
      const firstLine = lines[0];
      const path = firstLine.replace(/^@file[ \t]+/i, "").trim();
      const content = lines.slice(1).join("\n");

      if (!path) {
        msg.textContent = t("msg-clip-file-no-path");
        return;
      }
      if (!content.trim()) {
        msg.textContent = t("msg-clip-file-no-body");
        return;
      }
      enterFileMode(path, content);
      return;
    }

    if (filePathHidden) exitFileMode();
    const line = trimmed.split("\n").map((s) => s.trim())
      .find((s) => /^@[a-z0-9_]+\s/i.test(s)) || trimmed;
    $("#command-input").value = line;
    autoGrow($("#command-input"));
    msg.textContent = t("msg-clip-cmd");
  } catch (e) {
    msg.textContent = t("msg-clip-err").replace("{e}", e.message);
  }
};

$("#file-clear").onclick = () => exitFileMode(t("msg-file-cancel"));

// ---------- BYPASS ----------
function showBypassModal(cur) {
  const ov = $("#bypass-overlay");
  ov.classList.remove("hidden");
  ov.style.display = "flex";
  const active = !!(cur && cur.active);

  if (active) {
    const lvl = document.querySelector(`input[name="bypass-level"][value="${cur.level}"]`);
    if (lvl) lvl.checked = true;
    $("#bypass-prod").checked = (cur.level === "full") && !!cur.prod_ok;
  } else {
    const soft = document.querySelector('input[name="bypass-level"][value="soft"]');
    if (soft) soft.checked = true;
    $("#bypass-prod").checked = false;
  }
  $("#full-prod-row").classList.toggle("hidden",
      document.querySelector('input[name="bypass-level"]:checked').value !== "full");

  $("#btn-bypass-off").classList.toggle("hidden", !active);
}

function hideBypassModal() {
  const ov = $("#bypass-overlay");
  ov.classList.add("hidden");
  ov.style.display = "none";
}

$("#btn-bypass").onclick = () => showBypassModal(window._bypassState);
$("#btn-bypass-cancel").onclick = hideBypassModal;

$("#btn-bypass-on").onclick = async () => {
  const level = document.querySelector('input[name="bypass-level"]:checked').value;
  const prodOk = $("#bypass-prod").checked;
  if (level === "full" && !prodOk) {
    if (!confirm("FULL without prod_ok: destructive on prod targets will still require pin.\nContinue?")) return;
  } else if (level === "full" && prodOk) {
    if (!confirm("FULL + prod_ok: full autonomy, including destructive and prod.\nActivate?")) return;
  }
  const r = await api("POST", "/api/bypass/on", { level, prod_ok: prodOk });
  if (r.ok) { hideBypassModal(); pollState(); }
};

$("#btn-bypass-off").onclick = async () => {
  await api("POST", "/api/bypass/off");
  hideBypassModal();
  pollState();
};

document.querySelectorAll('input[name="bypass-level"]').forEach((r) => {
  r.onchange = () => {
    $("#full-prod-row").classList.toggle("hidden", r.value !== "full");
    if (r.value === "soft") $("#bypass-prod").checked = false;
  };
});

// ---------- kill / resume ----------
$("#btn-kill").onclick = async (ev) => {
  const btn = ev.currentTarget;
  if (btn.dataset.confirm !== "1") {
    btn.dataset.confirm = "1";
    btn.textContent = "⛔ Sure? Click again";
    setTimeout(() => { btn.dataset.confirm = ""; btn.textContent = t("btn-kill"); }, 4000);
    return;
  }
  btn.dataset.confirm = "";
  await api("POST", "/api/kill");
  pollState();
};

$("#btn-resume").onclick = async () => { await api("POST", "/api/resume"); pollState(); };

// ---------- старт ----------
initTerm();
applyLanguage();
setTokenBadge(token ? "ok" : "none");

$("#lang-select").onchange = (e) => {
  currentLang = e.target.value;
  try { localStorage.setItem("bridge_lang", currentLang); } catch {}
  applyLanguage();
  pollState();
  renderHistory();
};

async function bootstrap() {
  let gotToken = false;
  if (!token) {
    try {
      const r = await fetch("/api/boot");
      const d = await r.json().catch(() => ({}));
      if (d.token) {
        token = d.token;
        try { localStorage.setItem("bridge_token", token); } catch {}
        console.log("[bridge] token auto-caught");
        setTokenBadge("ok");
        gotToken = true;
      } else {
        showToken();
        return;
      }
    } catch (e) {
      console.warn("[bridge] boot fail:", e.message);
      showToken();
      return;
    }
  } else {
    setTokenBadge("ok");
  }
  startStream();
  pollState();
  renderHistory();
  // forceSync — только когда токен появился впервые: до этого POST
  // размера был невозможен. Периодический bootstrap не должен спамить.
  fitTerminal(true, gotToken);
}

bootstrap();
setInterval(bootstrap, 5000);
setInterval(pollState, 1000);

if ($("#hist-q") && $("#btn-hclear")) {
  setInterval(() => {
    const now = Date.now();
    if (!window._histTick || now - window._histTick > 5000) {
      window._histTick = now;
      renderHistory();
    }
  }, 5000);
  $("#hist-q").addEventListener("input", () => {
    clearTimeout(histTimer);
    histTimer = setTimeout(renderHistory, 300);
  });
  $("#btn-hclear").onclick = async () => {
    await api("POST", "/api/history/clear");
    renderHistory();
  };
  renderHistory();
}

$("#btn-stats-reset").onclick = async () => {
  await api("POST", "/api/stats/reset");
  pollState();
};