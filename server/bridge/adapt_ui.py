#!/usr/bin/env python3
"""Add the TWO separate chat lines to the Hermes ui.html.

Local line:    the Hermes gateway agent team (local Hermes models) -- /api/chat,
               /api/messages, /api/local-models, /api/local-model.
OpenRouter line: the OpenRouter API only -- /api/chat-openrouter,
               /api/messages-openrouter, /api/models/list (LIVE catalog, all
               474 models exactly as on https://openrouter.ai/models).
The two lines never mix: separate histories, separate model pickers,
separate endpoints. Switched from the menu (drawer) -- each line is its
own chat screen.

Run: python3 adapt_ui.py <path-to-ui.html>
Verifies every replacement matched exactly once; aborts loudly otherwise.
"""
import sys

P = sys.argv[1]
src = open(P, encoding="utf-8").read()

def rep(old, new, count=1):
    global src
    n = src.count(old)
    assert n == count, f"REPLACE FAILED (found {n}, expected {count}): {old[:90]!r}"
    src = src.replace(old, new)

# ---- 1. Branding (display name only -- the JS interfaces MuseClaw* stay) ---
rep("<h1>Muse-Claw</h1>", '<h1>muse_Hermes</h1> <span class="line-pill" id="line-pill">محلي</span>')
rep("<div><h2>Muse-Claw</h2><p>سيرفر داخلي على جهازك</p></div>",
    '<div><h2>muse_Hermes</h2><p>سيرفر Hermes المحلي</p></div>')
rep("الإصدار 1.3.13 • التحكم هنا داخلي فقط — لا يظهر للعلن",
    "الإصدار 1.0.0 • التحكم هنا داخلي فقط — لا يظهر للعلن")
# localStorage keys: a fresh app, fresh keys.
src = src.replace("museclaw-", "musehermes-")
assert "museclaw-" not in src, "museclaw- keys remain"

# ---- 2. CSS for the line pill + drawer line switcher -----------------------
anchor_css = ".usage-note{font-size:12px;opacity:.9;margin-top:5px}"
css_add = anchor_css + """
/* Two chat lines (Hermes): the active-line pill in the header + the line
   switcher in the drawer. Each line is its own chat screen. */
.line-pill{display:inline-block;font-size:11px;font-weight:700;color:var(--accent);border:1px solid var(--accent);border-radius:999px;padding:2px 8px;vertical-align:middle;margin-inline-start:6px}
.line-switch{display:flex;gap:8px;padding:10px 14px;border-bottom:1px solid var(--line)}
.line-switch button{flex:1;padding:10px 6px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--text);font-size:13px;font-weight:700;cursor:pointer}
.line-switch button.on{background:var(--accent);border-color:var(--accent);color:#fff}
.line-switch button small{display:block;font-weight:400;font-size:11px;opacity:.85;margin-top:2px}"""
rep(anchor_css, css_add)

# ---- 3. Drawer line switcher (before the nav) ------------------------------
rep('''    <nav class="drawer-nav">
      <button data-view="view-chat" data-tab="chat">''',
    '''    <div class="line-switch" role="group" aria-label="خط الشات">
      <button id="btn-line-local" type="button">الشات المحلي<small>موديلات Hermes على السيرفر</small></button>
      <button id="btn-line-or" type="button">شات OpenRouter<small>كل موديلات openrouter.ai</small></button>
    </div>
    <nav class="drawer-nav">
      <button data-view="view-chat" data-tab="chat">''')

# ---- 4. Line state + functions (after the token/usage state vars) -----------
anchor_state = "let usage = null, statusData = null, models = [], counts = {};"
state_add = anchor_state + """
/* ---------- two chat lines (Hermes) ---------- */
/* The two lines are COMPLETELY separate: different histories, different
   model pickers, different endpoints. The local line never touches
   OpenRouter; the OpenRouter line never touches the local models. */
let currentLine = localStorage.getItem("musehermes-line") || "local";
let orModel = localStorage.getItem("musehermes-or-model") || "";
let localModels = [], currentLocalModel = null;
function lineLabel() { return currentLine === "local" ? "محلي" : "OpenRouter"; }
function markLineUI() {
  const pill = $("#line-pill"); if (pill) pill.textContent = lineLabel();
  const bl = $("#btn-line-local"), bo = $("#btn-line-or");
  if (bl) bl.classList.toggle("on", currentLine === "local");
  if (bo) bo.classList.toggle("on", currentLine === "openrouter");
  const hint = $("#agent-hint");
  if (hint) hint.textContent = currentLine === "local"
    ? "الفريق شغال — اكتب وأي رسالة بتوصل للفريق"
    : "شات مباشر مع موديل OpenRouter — بدون فريق الوكلاء";
}
function setLine(line) {
  if (line !== "local" && line !== "openrouter") return;
  currentLine = line;
  try { localStorage.setItem("musehermes-line", line); } catch (e) {}
  markLineUI();
  closeDrawer();
  switchTab("chat");
  renderUsage();
  loadMessages();
}
async function loadLocalModels() {
  try {
    const d = await api("/api/local-models");
    localModels = d.models || []; currentLocalModel = (d.models || []).find((m) => m.id === d.current) || null;
  } catch (e) { /* silent; retry next open */ }
}
async function openLocalModels() {
  await loadLocalModels();
  const cur = currentLocalModel ? currentLocalModel.id : "";
  const rows = (localModels || []).map((m) => {
    const isCur = m.id === cur;
    return `<div class="model-row" style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:10px 2px;border-bottom:1px solid var(--line)">
      <div><b>${esc(m.name)}</b><div class="muted">${esc(m.size || "")} • ${esc(m.speed || "")} • سياق ${esc(String(m.ctx || ""))}</div></div>
      <button class="btn${isCur ? "" : " ghost"}" data-local-model="${esc(m.id)}" ${isCur ? "disabled" : ""}>${isCur ? "الحالي ✓" : "استخدمه دلوقتي"}</button>
    </div>`;
  }).join("");
  openSheet("الموديلات المحلية — Hermes", `<div class="muted" style="margin-bottom:6px">كل الموديلات المحلية على السيرفر — التبديل بيعيد تشغيل llama-server بالموديل اللي تختاره، والخط المحلي عمره ما بيلمس OpenRouter.</div>` + rows);
  document.querySelectorAll("[data-local-model]").forEach((b) => {
    b.addEventListener("click", async () => {
      const id = b.getAttribute("data-local-model");
      b.disabled = true; b.textContent = "بيبدّل…";
      try {
        const d = await api("/api/local-model", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ model: id }) });
        if (d && d.ok) { toast("اتبدّل للموديل المحلي ✅"); await loadLocalModels(); renderUsage(); openLocalModels(); }
        else toast("تعذّر التبديل — الموديل لسه بيتحمّل؟");
      } catch (e) { toast("تعذّر التبديل — جرّب تاني"); }
    });
  });
}
function openModelPicker() {
  if (currentLine === "local") { openLocalModels(); return; }
  loadUsage().then(openModels);
}"""
rep(anchor_state, state_add)

# ---- 5. loadMessages: per-line history --------------------------------------
rep('''async function loadMessages() {
  try {
    const d = await api("/api/messages");''',
    '''async function loadMessages() {
  try {
    const d = await api(currentLine === "local" ? "/api/messages" : "/api/messages-openrouter");''')
rep('''      const d = await api("/api/messages").catch(() => null);
      if (d) renderMessages(d.messages || []);''',
    '''      const d = await api(currentLine === "local" ? "/api/messages" : "/api/messages-openrouter").catch(() => null);
      if (d) renderMessages(d.messages || []);''')

# ---- 6. sendText: per-line endpoint -----------------------------------------
rep('''    const body = { text };
    if (replyTarget) body.reply_to = replyTarget.text;
    const res = await api("/api/chat", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body), timeout: 300000, noRetryOnTimeout: true });''',
    '''    const body = { text };
    if (currentLine === "local") {
      if (replyTarget) body.reply_to = replyTarget.text;
    } else {
      if (orModel) body.model = orModel;
    }
    const chatPath = currentLine === "local" ? "/api/chat" : "/api/chat-openrouter";
    const res = await api(chatPath, { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body), timeout: 300000, noRetryOnTimeout: true });''')

# ---- 7. renderUsage: local line shows the current local model --------------
rep('''function renderUsage() {
  if (!usage) return;''',
    '''function renderUsage() {
  if (currentLine === "local") {
    const fill = $("#usage-fill"), text = $("#usage-text"), note = $("#usage-note"), reset = $("#usage-reset");
    const m = currentLocalModel;
    text.innerHTML = m ? `الموديل المحلي الحالي: <b>${esc(m.name)}</b>` : "<b>الموديل المحلي</b> — بيتحمّل…";
    fill.style.width = "100%"; fill.className = "usage-fill";
    reset.textContent = "";
    note.textContent = m ? `${esc(m.size || "")} • ${esc(m.speed || "")} — شغال محلي، من غير API` : "";
    return;
  }
  if (!usage) return;''')

# ---- 8. Model buttons -> per-line picker ------------------------------------
rep('''$("#btn-model").addEventListener("click", () => { loadUsage().then(openModels); });''',
    '''$("#btn-model").addEventListener("click", openModelPicker);''')
rep('''$("#btn-models").addEventListener("click", () => { loadUsage().then(openModels); });''',
    '''$("#btn-models").addEventListener("click", openModelPicker);''')
rep('''$("#btn-oc-models").addEventListener("click", () => { loadUsage().then(openModels); });''',
    '''$("#btn-oc-models").addEventListener("click", openModelPicker);''')

# ---- 9. Wire the drawer line buttons + init the line UI --------------------
rep('''$("#btn-menu").addEventListener("click", openDrawer);''',
    '''$("#btn-menu").addEventListener("click", openDrawer);
$("#btn-line-local").addEventListener("click", () => setLine("local"));
$("#btn-line-or").addEventListener("click", () => setLine("openrouter"));''')
rep('''  loadMessages(); loadUsage(); loadStatus(); loadFleetAgents();''',
    '''  markLineUI(); loadLocalModels().then(renderUsage); loadMessages(); loadUsage(); loadStatus(); loadFleetAgents();''')

# ---- 10. OpenRouter model picker: remember the picked model -----------------
# In Muse-Claw, picking a model applied it as the GATEWAY primary (the
# gateway's model WAS the OpenRouter model). In Hermes the gateway's model
# is the LOCAL model (hermes-local), so picking here must NOT touch the
# gateway -- it only sets the OpenRouter line's model (orModel), which
# /api/chat-openrouter uses. The fallback chain still runs behind it.
rep('''      const d = await api("/api/models/apply", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ primary: id, fallbacks: currentFallbacks, allow_paid_fallbacks: true }) });
      if (d.ok) { toast("تم — النموذج الحالي: " + id.split("/").pop()); closeSheet(); loadUsage(); }
      else toast("تعذّر التبديل");''',
    '''      orModel = id;
      try { localStorage.setItem("musehermes-or-model", id); } catch (e) {}
      toast("تم — موديل شات OpenRouter: " + id.split("/").pop());
      closeSheet(); renderUsage();''')

open(P, "w", encoding="utf-8").write(src)
print("OK - adapted", P)
