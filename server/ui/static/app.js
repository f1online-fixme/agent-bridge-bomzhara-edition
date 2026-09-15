/* agent-bridge panel — v22
   v22: единая карточка «Выполнение» (команда + @file из буфера),
   автоочистка полей после успеха, цветные бордеры карточек
   (жёлтый = клик, красный = пин). Остальное — v22. */
console.log("[bridge] app.js v22");

const $ = (s) => document.querySelector(s);
let token = "";
try { token = localStorage.getItem("bridge_token") || ""; } catch {}
let term = null;
let streaming = false;
let filePathHidden = "";   // путь файла из буфера (до отправки)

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
  hideToken();                    // сам ставит бейдж ok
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
const historyStore = {};   // id -> raw команда

function updateAges(box) {
  const now = Date.now() / 1000;
  box.querySelectorAll(".approval").forEach((el) => {
    const c = parseFloat(el.dataset.created);
    const ageEl = el.querySelector(".age");
    if (ageEl && !isNaN(c)) ageEl.textContent = Math.max(0, Math.round(now - c)) + "с";
  });
}

async function pollState() {
  if (!token) return;                 // токен ещё подхватывается (bootstrap рулит)

  const st = await api("GET", "/api/state");
  if (st.status === 403) {
    // токен протух/сменён: молча сбросить — bootstrap-интервал подхватит новый через /api/boot
    token = "";
    streaming = false;
    lastTermId = null;                // сервер мог перезапуститься — ресинхрон терминала
    return;
  }
  if (!st.ok) return;
  setTokenBadge(token ? "ok" : "none");

  const d = st.data;
  if (d.term && d.term.stream_len !== undefined && lastTermId > d.term.stream_len) {
    lastTermId = null;
    if (term && term.reset) { term.reset(); term.writeln("[bridge] сервер перезапущен — сессия новая"); }
  }
  if (d.term && term && term.resize && (term.cols !== d.term.cols || term.rows !== d.term.rows)) {
    term.resize(d.term.cols, d.term.rows);
  }
  badge($("#b-shell"), "shell " + (d.health.shell_alive ? "жив" : "УМЕР"), d.health.shell_alive ? "ok" : "err");
  badge($("#b-ready"), d.health.ready ? "ready" : "init…", d.health.ready ? "ok" : "warn");
  badge($("#b-busy"), d.health.busy ? ("занят " + d.health.current) : "свободен", d.health.busy ? "warn" : "ok");
  const br = d.breaker;
  badge($("#b-breaker"), `CB ${br.consecutive}/${br.max_consecutive}`, br.tripped ? "err" : "ok");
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
    const card = document.createElement("div");
    card.className = "approval " + (p.action === "confirm_id" ? "pin-required" : "click-only");
    card.dataset.aprId = p.id;
    card.dataset.created = p.created;
    card.innerHTML = `
      <div class="row">
        <span class="target">@${esc(p.target)}</span>
        <span class="badge act-${esc(p.action)}">${esc(p.action)}</span>
        <span class="badge tier-${esc(p.tier)}">${esc(p.tier)}</span>
        ${isFile ? '<span class="badge">файл</span>' : ""}
        ${p.edited ? '<span class="badge">правлена</span>' : ""}
        <span class="age">${age}с</span>
      </div>
      <div class="code-line">код: <span class="code">${esc(p.code)}</span></div>
      <pre class="cmd">${esc(p.raw)}</pre>
      <pre class="rewritten">${esc(p.rewritten)}</pre>
      <div class="rule">${esc(p.rule)}</div>
      <div class="row buttons">
        ${p.action === "confirm_id" ? '<input class="typed" maxlength="4" placeholder="пин">' : ""}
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
  const r = await api("GET", "/api/history?q=" + encodeURIComponent(q) + "&limit=30");
  if (!r.ok) return;
  const items = r.data.items || [];
  $("#hist-count").textContent = items.length ? `(${items.length})` : "";
  box.innerHTML = items.map((x) => {
    historyStore[x.id] = x.raw;
    return `<div class="recent"><button class="do-replay" data-hid="${esc(x.id)}" title="Повторить">↻</button> <span class="st ${esc(x.state)}">${esc(x.state)}</span> <span class="rc">${x.exit_code ?? "-"}</span> <code>${esc(x.raw)}</code></div>`;
  }).join("") || '<div class="empty">пусто</div>';
  box.querySelectorAll(".do-replay").forEach((b) => {
    b.onclick = () => {
      const raw = historyStore[b.dataset.hid];
      if (!raw) return;
      $("#command-input").value = raw;
      $("#command-input").focus();
    };
  });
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
    const r = await api("POST", "/api/file", { target: "local", path: filePathHidden, content });
    msg.textContent = r.ok ? "ждёт карточки → пин в панели"
                           : ("HTTP " + r.status + ": " + JSON.stringify(r.data));
    if (r.ok) {
      cmdInput.value = "";
      $("#file-content").value = "";
      filePathHidden = "";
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
  if (r.ok) cmdInput.value = "";          // автоочистка после успешной отправки
  renderHistory();
  pollState();
}

 $("#btn-run").onclick = runCommand;
 $("#command-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); runCommand(); }
});

 $("#btn-clip").onclick = async () => {
  const msg = $("#run-msg");
  try {
    const text = await navigator.clipboard.readText();
    // @file-блок из буфера?
    const m = text.match(/^@file[ \t]+(.+)[\r\n]+([\s\S]*)$/);
    if (m) {
      filePathHidden = m[1].trim();
      $("#file-content").value = m[2];
      msg.textContent = "файл: " + filePathHidden + " — «Выполнить» отправит карточку";
      return;
    }
    // команда (первая @-строка или весь текст)
    const line = text.split("\n").map((s) => s.trim())
      .find((s) => /^@[a-z0-9_]+\s/i.test(s)) || text.trim();
    $("#command-input").value = line;
    msg.textContent = "команда из буфера — «Выполнить»";
  } catch (e) {
    msg.textContent = "буфер недоступен: " + e.message + " (кликни по странице и повтори)";
  }
};

// ---------- kill / resume ----------
 $("#btn-kill").onclick = async () => {
  if (!confirm("STOP: прервать команду, очистить очередь, поставить мост на паузу?")) return;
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
      } else { showToken(); return; }
    } catch (e) { console.warn("[bridge] boot fail:", e.message); showToken(); return; }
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