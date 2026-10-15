/* agent-bridge panel — v36
   v36: модалка BYPASS — три кнопки (Отмена / Включить / Выключить).
        Раньше «Активировать» и «Выключить» скрывались друг за другом,
        из-за чего нельзя было переключить soft ↔ full без предварительного
        отключения. Теперь «Включить» всегда видна и применяет текущий
        выбор radio/checkbox; «Выключить» — только когда BYPASS активен.
   v29: подкраска команд в Истории по tier.
   v26: строка «Из буфера / ✕ Отменить / Записать» — единый стиль.
   v25: файл-режим «Из буфера» — путь в command-input, статистика в подсказке.
   v24.1: карточка под soft — без пина, бейдж ⚡ soft, оранжевая рамка. */
console.log("[bridge] app.js v36");

const $ = (s) => document.querySelector(s);
let token = "";
try { token = localStorage.getItem("bridge_token") || ""; } catch {}
let term = null;
let streaming = false;
let filePathHidden = "";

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
  if (state === "ok") badge(ab, "токен: есть ✓", "ok");
  else if (state === "none") badge(ab, "токен: нет", "err");
  else badge(ab, "токен: ?", "warn");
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
  if (!v) { err.textContent = "введи токен"; err.classList.remove("hidden"); return; }
  try {
    const r = await fetch("/api/health", { headers: { "X-Bridge-Token": v } });
    if (!r.ok) { err.textContent = "токен не принят (HTTP " + r.status + ")"; err.classList.remove("hidden"); return; }
  } catch (e) {
    err.textContent = "сервер недоступен: " + e; err.classList.remove("hidden"); return;
  }
  token = v;
  try { localStorage.setItem("bridge_token", token); } catch {}
  console.log("[bridge] токен принят, закрываю модалку");
  hideToken();
  startStream();
  pollState();
}

$("#token-save").onclick = saveToken;
$("#token-input").addEventListener("keydown", (e) => { if (e.key === "Enter") saveToken(); });

// ---------- терминал ----------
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
    buf += d;
    clearTimeout(t);
    t = setTimeout(async () => { const c = buf; buf = ""; await api("POST", "/api/type", { text: c, submit: false }); }, 25);
  });
}

let lastTermId = null;

function startStream() {
  if (streaming) return;
  streaming = true;
  streamTerm();
}

async function streamTerm() {
  const q = (lastTermId === null || lastTermId === -1) ? "?since=-1" : `?since=${lastTermId}`;
  let resp;
  try { resp = await fetch("/api/term" + q, { headers: { "X-Bridge-Token": token } }); }
  catch { setTimeout(streamTerm, 1500); return; }
  if (resp.status === 403) { streaming = false; return; }
  if (!resp.ok || !resp.body) { setTimeout(streamTerm, 1500); return; }
  const reader = resp.body.getReader();
  const dec = new TextDecoder();
  let acc = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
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
  setTimeout(streamTerm, 500);
}

// ---------- состояние ----------
function badge(el, text, cls) { el.textContent = text; el.className = "badge " + cls; }
function esc(s) { const d = document.createElement("div"); d.textContent = s ?? ""; return d.innerHTML; }

let pendingSig = "";
const typedBuf = {};

function autoGrow(el) {
  if (!el) return;
  el.style.height = "auto";
  el.style.height = Math.min(el.scrollHeight, 200) + "px";   // потолок 200px
}

const historyStore = {};   // hid -> raw команда

function updateAges(box) {
  const now = Date.now() / 1000;
  box.querySelectorAll(".approval").forEach((el) => {
    const c = parseFloat(el.dataset.created);
    const ageEl = el.querySelector(".age");
    if (ageEl && !isNaN(c)) ageEl.textContent = Math.max(0, Math.round(now - c)) + "с";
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
  if (d.term && d.term.stream_len !== undefined && lastTermId > d.term.stream_len) {
    lastTermId = null;
    if (term && term.reset) {
      term.reset();
      term.writeln("[bridge] сервер перезапущен — новая сессия");
    }
  }
  if (d.term && term && term.resize && (term.cols !== d.term.cols || term.rows !== d.term.rows)) {
    term.resize(d.term.cols, d.term.rows);
  }
  badge($("#b-shell"), "shell " + (d.health.shell_alive ? "жив" : "УМЕР"), d.health.shell_alive ? "ok" : "err");
  badge($("#b-ready"), d.health.ready ? "ready" : "init…", d.health.ready ? "ok" : "warn");
  badge($("#b-busy"), d.health.busy ? ("занят " + d.health.current) : "свободен", d.health.busy ? "warn" : "ok");
  const stt = d.stats || {};
  $("#st-total").textContent = stt.total ?? 0;
  $("#st-err").textContent = stt.errors ?? 0;
  $("#st-rep").textContent = stt.repeats ?? 0;
  const lc = stt.last_command_ts;
  $("#st-last").textContent = lc ? Math.max(0, Math.round(Date.now() / 1000 - lc)) : "—";  
  badge($("#b-breaker"), `📋 ${stt.total ?? 0} | ⚠ ${stt.errors ?? 0} | ↻ ${stt.repeats ?? 0}`,
        (stt.errors ?? 0) > 5 ? "warn" : "ok");

  // BYPASS-бейдж
  const bb = $("#b-bypass");
  if (bb) {
    if (d.bypass && d.bypass.active) {
      // v36: +prod показываем ТОЛЬКО при level=full и prod_ok. Для soft
      // prod_ok не имеет смысла (карточки всех destructive/prod-команд
      // требуют кнопочного подтверждения).
      const prodTag = (d.bypass.level === "full" && d.bypass.prod_ok) ? "+prod" : "";
      badge(bb, `⚡ BYPASS ${d.bypass.level}${prodTag}`, "err");		
      bb.style.animation = "blink 1s infinite";
      window._bypassState = d.bypass;          // ← ДОБАВЛЕНО
    } else {
      bb.classList.add("hidden");
      bb.style.animation = "";
      window._bypassState = { active: false, level: "off", prod_ok: false };  // ← ДОБАВЛЕНО
    }
  }

  $("#b-paused").classList.toggle("hidden", !d.paused);
  $("#btn-resume").classList.toggle("hidden", !d.paused);
  renderPending(d.pending);
  const ads = d.adapters || {};
  const ab = $("#b-adapter");
  if (ab) {
    const names = Object.keys(ads);
    if (!names.length) badge(ab, "адаптеры: нет сигнала", "warn");
    else {
      const parts = names.map((n) => `${n}:${ads[n].selectors_ok ? "OK" : "СЛОМАН"}`);
      const allOk = names.every((n) => ads[n].selectors_ok);
      badge(ab, "адаптеры " + parts.join(" "), allOk ? "ok" : "err");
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
  if (!list.length) { box.innerHTML = '<div class="empty">пусто</div>'; return; }

  for (const p of list) {
    const buf = typedBuf[p.id] || {};
    const age = Math.max(0, Math.round(Date.now() / 1000 - p.created));
    const isFile = p.kind === "file";
    const editBlock = isFile ? "" :
      '<div class="edit-area hidden"><textarea rows="3"></textarea><button class="do-save">Сохранить план</button></div>';
    // pinRequired: только если action=confirm_id и карточка НЕ создана под bypass soft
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
        ${isFile ? '<span class="badge">файл</span>' : ""}
        ${p.edited ? '<span class="badge">правлена</span>' : ""}
        ${p.bypass_soft ? '<span class="badge bypass-soft" title="bypass soft: пин не требуется">⚡ soft</span>' : ""}
        <span class="age">${age}с</span>
      </div>
      <div class="code-line">код: <span class="code">${esc(p.code)}</span></div>
      ${p.bypass_soft ? '<div class="bypass-note">⚡ bypass soft — подтверждение кнопкой «Выполнить», пин не требуется</div>' : ""}
      <pre class="cmd" title="команда без обёртки сервера">${esc(p.raw)}</pre>
      <pre class="rewritten" title="команда с обёрткой сервера">${esc(p.rewritten)}</pre>
      <div class="rule">${esc(p.rule)}</div>
      <div class="row buttons">
        ${pinRequired ? '<input class="typed" maxlength="2" placeholder="пин">' : ""}	  
        <button class="primary do-approve">✓ Выполнить</button>
        ${isFile ? "" : '<button class="do-edit">✎ Править</button>'}
        <button class="danger do-reject">✗ Отклонить</button>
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
        $("#run-msg").textContent = "✓ записан: " + r.data.written +
          " (" + r.data.bytes + " B" + (r.data.backup ? ", бэкап " + r.data.backup : "") + ")";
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
      card.querySelector(".msg").textContent = r.ok ? "план обновлён" : ("HTTP " + r.status + ": " + JSON.stringify(r.data));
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

async function renderHistory() {
  const box = $("#history");
  const qEl = $("#hist-q");
  if (!box || !qEl) return;
  const q = qEl.value.trim();
  const r = await api("GET", "/api/history?q=" + encodeURIComponent(q) + "&limit=150");
  if (!r.ok) return;
  const items = r.data.items || [];
  $("#hist-count").textContent = items.length ? `(${items.length})` : "";

  // группировка по датам: заголовок-дата перед первым элементом группы
  let html = "";
  let lastDate = null;
  for (const x of items) {
    historyStore[x.id] = x.raw;
    const d = (x.date || "").split(" ")[0];   // только дата, без времени
    if (d !== lastDate) {
      html += `<div class="hist-date">${esc(d || "без даты")}</div>`;
      lastDate = d;
    }
    // подкраска команды по tier: read_only — дефолт, остальные — серверными классами
    const tierCls = x.tier ? ` class="tier-${esc(x.tier)}"` : "";
    html += `<div class="recent"><button class="do-replay" data-hid="${esc(x.id)}" title="Повторить">↻</button> <span class="st ${esc(x.state)}">${esc(x.state)}</span> <span class="rc">${x.exit_code ?? "-"}</span> <code${tierCls}>${esc(x.raw)}</code></div>`;
  }
  box.innerHTML = html || '<div class="empty">пусто</div>';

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

// ---------- ФАЙЛ-РЕЖИМ (@file из буфера) ----------
// filePathHidden и #file-content — скрытое хранилище.
// В UI файл показан «шапкой» @file <путь> в #command-input (readonly)
// + статистика в подсказке + кнопка «Записать» + кнопка «✕ Отменить».

function fmtBytes(b) {
  if (b < 1024) return b + " B";
  if (b < 1024 * 1024) return (b / 1024).toFixed(1) + " КБ";
  return (b / 1024 / 1024).toFixed(2) + " МБ";
}

function fileStats(content) {
  if (!content) return { lines: 0, nonEmpty: 0, bytes: 0 };
  const lines = content.split(/\r?\n/);
  // trailing empty element после финального \n — не «строка»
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
  $("#run-msg").textContent =
    `файл · ${st.lines} строк · ${st.nonEmpty} непустых · ${fmtBytes(st.bytes)} · «Записать» → карточка`;

  $("#btn-run").textContent = "Записать";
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

  $("#btn-run").textContent = "Выполнить";
  $("#file-clear").classList.add("hidden");
  $("#run-msg").textContent = hint || "";
}

// ---------- выполнение (единая карточка) ----------
async function runCommand() {
  const msg = $("#run-msg");
  const cmdInput = $("#command-input");
  const content = $("#file-content").value;

  // ФАЙЛ: контент заполнен (из буфера)
  if (content.trim()) {
    if (!filePathHidden) { msg.textContent = "файл без пути — вставь @file из буфера"; return; }
    msg.textContent = "…";
    const btnRun = $("#btn-run");
    btnRun.disabled = true;
    try {
      const r = await api("POST", "/api/file", { target: "local", path: filePathHidden, content });
      if (r.ok) {
        exitFileMode("ждёт карточки → пин в панели");
      } else {
        msg.textContent = "HTTP " + r.status + ": " + JSON.stringify(r.data);
      }
    } finally {
      btnRun.disabled = false;
    }
    pollState();
    return;
  }

  // КОМАНДА
  const raw = cmdInput.value.trim();
  if (!raw) { msg.textContent = "пусто"; return; }
  msg.textContent = "…";
  const r = await api("POST", "/api/exec", { raw, wait_seconds: 15 });
  msg.textContent = r.ok ? "" : ("HTTP " + r.status + ": " + JSON.stringify(r.data));
  if (r.ok) {
    cmdInput.value = "";
    autoGrow(cmdInput);          // сброс высоты при очистке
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

    // Явное распознавание @file — ДО общего fallback'а. Иначе «@file C:\path»
    // без тела уйдёт в #command-input как команда и сервер ответит
    // 422 data_block («@file-блоки данных — доставка в этапе 3»).
    if (/^@file\b/i.test(trimmed)) {
      const lines = trimmed.split(/\r?\n/);
      const firstLine = lines[0];
      const path = firstLine.replace(/^@file[ \t]+/i, "").trim();
      const content = lines.slice(1).join("\n");

      if (!path) {
        msg.textContent = "буфер содержит @file без пути";
        return;
      }
      if (!content.trim()) {
        msg.textContent = "буфер содержит @file без содержимого — нечего отправлять";
        return;
      }
      enterFileMode(path, content);
      return;
    }

    // Не @file: если были в file-режиме — выходим и заполняем как команду.
    if (filePathHidden) exitFileMode();
    const line = trimmed.split("\n").map((s) => s.trim())
      .find((s) => /^@[a-z0-9_]+\s/i.test(s)) || trimmed;
    $("#command-input").value = line;
    autoGrow($("#command-input"));
    msg.textContent = "команда из буфера — «Выполнить»";
  } catch (e) {
    msg.textContent = "буфер недоступен: " + e.message + " (кликни по странице и повтори)";
  }
};

$("#file-clear").onclick = () => exitFileMode("файл отменён");

// ---------- BYPASS ----------
// v36: три кнопки — Отмена / Включить / Выключить.
// Раньше «Активировать» и «Выключить» были взаимоисключающими (одна скрывалась,
// когда показывалась другая), из-за чего нельзя было переключить soft↔full
// без предварительного отключения. Теперь:
//  - «Отмена» — всегда видна, закрывает модалку ничего не меняя;
//  - «Включить BYPASS» — всегда видна, применяет текущий выбор radio/checkbox
//    (в т.ч. повторно — для перехода soft→full / full→soft);
//  - «Выключить BYPASS» — видна только когда BYPASS активен.
function showBypassModal(cur) {
  const ov = $("#bypass-overlay");
  ov.classList.remove("hidden");
  ov.style.display = "flex";
  const active = !!(cur && cur.active);

  // предзаполнение элементов текущим состоянием
  if (active) {
    const lvl = document.querySelector(`input[name="bypass-level"][value="${cur.level}"]`);
    if (lvl) lvl.checked = true;
    // v36: prod_ok осмыслен только для full. При soft всегда off.
    $("#bypass-prod").checked = (cur.level === "full") && !!cur.prod_ok;
  } else {
    const soft = document.querySelector('input[name="bypass-level"][value="soft"]');
    if (soft) soft.checked = true;
    $("#bypass-prod").checked = false;
  }
  // radio full → показать чекбокс prod
  $("#full-prod-row").classList.toggle("hidden",
      document.querySelector('input[name="bypass-level"]:checked').value !== "full");

  // «Выключить BYPASS» — только при активном режиме
  $("#btn-bypass-off").classList.toggle("hidden", !active);
}

function hideBypassModal() {
  const ov = $("#bypass-overlay");
  ov.classList.add("hidden");
  ov.style.display = "none";
}

$("#btn-bypass").onclick = () => showBypassModal(window._bypassState);
$("#btn-bypass-cancel").onclick = hideBypassModal;

// v36: «Включить BYPASS» — применяет текущий выбор. Если BYPASS уже активен
// с другим уровнем, сервер перезапишет состояние (bypass.on() сбрасывает
// counter и started, ставит новый level/prod_ok).
$("#btn-bypass-on").onclick = async () => {
  const level = document.querySelector('input[name="bypass-level"]:checked').value;
  const prodOk = $("#bypass-prod").checked;
  if (level === "full" && !prodOk) {
    // FULL без prod_ok — работаем, но подтверждаем намерение: модель может
    // быть на prod-целях — отказываемся в диалоге, если не отмечен prod
    if (!confirm("FULL без prod_ok: destructive на prod-целях всё равно потребует пин.\nПродолжить?")) return;
  } else if (level === "full" && prodOk) {
    if (!confirm("FULL + prod_ok: полная автономия, включая destructive и prod-цели.\nАктивировать?")) return;
  }
  const r = await api("POST", "/api/bypass/on", { level, prod_ok: prodOk });
  if (r.ok) { hideBypassModal(); pollState(); }
};

$("#btn-bypass-off").onclick = async () => {
  await api("POST", "/api/bypass/off");
  hideBypassModal();
  pollState();
};

// radio full ↔ soft: показать/скрыть prod-чекбокс
document.querySelectorAll('input[name="bypass-level"]').forEach((r) => {
  r.onchange = () => {
    $("#full-prod-row").classList.toggle("hidden", r.value !== "full");
    // v36: переключение на soft немедленно снимает prod-чекбокс —
    // в soft он не имеет смысла (destructive/prod идут через карточку).
    if (r.value === "soft") $("#bypass-prod").checked = false;
  };
});

// ---------- kill / resume ----------
$("#btn-kill").onclick = async (ev) => {
  const btn = ev.currentTarget;
  if (btn.dataset.confirm !== "1") {
    btn.dataset.confirm = "1";
    btn.textContent = "⛔ Точно? Клик ещё раз";
    setTimeout(() => { btn.dataset.confirm = ""; btn.textContent = "⛔ STOP"; }, 4000);
    return;
  }
  btn.dataset.confirm = "";
  await api("POST", "/api/kill");
  pollState();
};

$("#btn-resume").onclick = async () => { await api("POST", "/api/resume"); pollState(); };

// ---------- старт ----------
initTerm();
setTokenBadge(token ? "ok" : "none");

async function bootstrap() {
  if (!token) {
    try {
      const r = await fetch("/api/boot");
      const d = await r.json().catch(() => ({}));
      if (d.token) {
        token = d.token;
        try { localStorage.setItem("bridge_token", token); } catch {}
        console.log("[bridge] токен авто-подхвачен");
        setTokenBadge("ok");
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
}

bootstrap();
setInterval(bootstrap, 5000);
setInterval(pollState, 1000);

// история: троттлинг 5с + поиск + очистка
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


// статистика: сброс счётчиков
$("#btn-stats-reset").onclick = async () => {
  await api("POST", "/api/stats/reset");
  pollState();
};