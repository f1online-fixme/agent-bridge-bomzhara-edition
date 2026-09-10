chrome.storage.local.get("bridge_token").then(({ bridge_token }) => {
  document.getElementById("t").value = bridge_token || "";
});
document.getElementById("s").onclick = async () => {
  await chrome.storage.local.set({ bridge_token: document.getElementById("t").value.trim() });
  document.getElementById("st").textContent = " ✓ сохранён";
};