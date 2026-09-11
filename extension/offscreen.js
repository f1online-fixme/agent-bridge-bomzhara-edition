console.log("[bridge-offscreen] v1");
let token = "", lastId = 0;

async function loadToken() {
  token = (await chrome.storage.local.get("bridge_token")).bridge_token || "";
}

async function loop() {
  const q = lastId > 0 ? `?since=${lastId}` : "?since=0";
  let resp;
  try {
    resp = await fetch("http://127.0.0.1:8765/ext/events" + q,
                       { headers: { "X-Bridge-Token": token } });
  } catch { setTimeout(loop, 2000); return; }
  if (resp.status === 403) { setTimeout(() => loadToken().then(loop), 4000); return; }
  if (!resp.ok || !resp.body) { setTimeout(loop, 2000); return; }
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
      if (id !== null) lastId = parseInt(id, 10);
      if (!data) continue;
      try {
        chrome.runtime.sendMessage({ type: "bridgeEvent", event: JSON.parse(data) }).catch(() => {});
      } catch {}
    }
  }
  setTimeout(loop, 700);
}

loadToken().then(loop);