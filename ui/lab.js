"use strict";
const $ = (id) => document.getElementById(id);
const cash = (n) => n.toLocaleString("en-US") + "z";
const num = (n) => String(n).padStart(2, "0");
let token = "", account = null, active = 1, mode = "register";
let online = false, busy = false, pending = null, polling = false, generation = 0;
const labels = {create:"Save created", buy:"Supply purchased", travel:"Checkpoint",
                drop:"Earned chip", refund:"Purchase refunded", relocate:"Position restored"};

function text(id, str) { $(id).textContent = str; }
function note(str = "", warning = false) {
  text("message", str);
  $("message").hidden = !str;
  $("message").className = warning ? "warn" : "";
}
function authError(str = "") {
  text("authError", str);
  $("authError").hidden = !str;
}
function setMode(next) {
  mode = next;
  for (const id of ["register", "login"]) $(id).setAttribute("aria-pressed", String(mode === id));
  text("submit", mode === "register" ? "Create account" : "Sign in");
  text("tip", mode === "register" ? "Use a new password just for this local test."
                                  : "Signing in here closes your previous session.");
  $("password").value = "";
  $("password").autocomplete = mode === "register" ? "new-password" : "current-password";
  authError();
}
function lockControls() {
  const lock = busy || !online;
  for (const id of ["submit", "retry", "logout"]) $(id).disabled = lock;
  for (const id of ["register", "login", "user", "password"]) $(id).disabled = busy;
  for (const btn of document.querySelectorAll("#slots button, #create, #travel, #drop, #buy, #interrupt")) {
    btn.disabled = lock || !!pending;
  }
  $("retry").hidden = !pending;
  if (account && account.slots[active-1].state?.zenny < 100) {
    $("buy").disabled = $("interrupt").disabled = true;
  }
}
function connected(value) {
  online = value;
  $("offline").hidden = value;
  $("status").className = value ? "status on" : "status";
  text("status", value ? "Server online" : "Disconnected");
  lockControls();
}
function child(parent, tag, str) {
  const el = document.createElement(tag);
  el.textContent = str;
  parent.append(el);
  return el;
}
function showAccount(snapshot) {
  const changed = !account || account.name !== snapshot.name ||
    snapshot.slots.some((s, i) => s.revision !== account.slots[i].revision);
  account = snapshot;
  $("auth").hidden = true;
  $("desk").hidden = false;
  text("who", account.name);
  if (changed) draw();
}
function draw() {
  $("slots").replaceChildren();
  for (const s of account.slots) {
    const button = child($("slots"), "button", "");
    button.className = "slot";
    button.setAttribute("aria-pressed", String(s.slot === active));
    child(button, "em", num(s.slot));
    const words = child(button, "span", s.state?.location || "Empty slot");
    child(words, "small", s.state ? "Continue · R" + s.revision : "New save");
    button.onclick = () => { active = s.slot; note(); draw(); };
  }
  const current = account.slots[active-1], state = current.state;
  text("active", "SAVE " + num(active));
  text("rev", state ? "Revision " + current.revision : "Available");
  $("empty").hidden = !!state;
  $("filled").hidden = $("journal").hidden = !state;
  if (state) {
    text("place", state.location);
    text("money", cash(state.zenny));
    text("items", state.supplies);
    text("bound", state.story);
    text("earned", state.earned);
    $("history").replaceChildren();
    for (const r of current.history) {
      const line = child($("history"), "div", "");
      line.className = "receipt";
      child(line, "span", "R" + r.revision);
      const extra = r.source ? " · R" + r.source : r.action === "travel" ? " · " + r.location : "";
      child(line, "b", labels[r.action] + extra);
      const time = new Date(r.at);
      const stamp = child(line, "time", time.toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"}));
      stamp.dateTime = r.at;
      stamp.title = time.toLocaleString();
      child(line, "strong", cash(r.zenny));
    }
  }
  lockControls();
}
function leave(reason = "") {
  token = "";
  active = 1;
  account = pending = null;
  note();
  $("auth").hidden = false;
  $("desk").hidden = true;
  $("slots").replaceChildren();
  $("history").replaceChildren();
  setMode("login");
  authError(reason);
}
async function api(route, body, loseReply = false) {
  const headers = {};
  if (token) headers.Authorization = "Bearer " + token;
  if (loseReply) headers["X-Test-Lose-Reply"] = "1";
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const timer = new AbortController();
  const timeout = setTimeout(() => timer.abort(), 6000);
  try {
    const res = await fetch("/api/" + route, {method: body === undefined ? "GET" : "POST",
      signal: timer.signal, headers, body: JSON.stringify(body), cache:"no-store",
      credentials:"omit", redirect:"error"});
    const obj = await res.json();
    if (!res.ok) throw Object.assign(new Error(obj.error || "Request failed."), {status:res.status});
    return obj;
  } finally { clearTimeout(timeout); }
}
function failure(err) {
  if (err.status === 401 && token) { leave(err.message); return; }
  if (!err.status || err.status >= 500) connected(false);
  const msg = err.status ? err.message : "The server did not respond. Check that it is running.";
  if (account) note(msg, true);
  else authError(msg);
}
async function poll() {
  if (polling || busy) return;
  polling = true;
  const version = generation;
  try {
    const data = await api(token ? "saves" : "health");
    if (version !== generation) return;
    connected(true);
    if (token && !pending) showAccount(data);
  } catch (e) {
    if (version === generation) {
      if (e.status === 401) leave(e.message);
      else connected(false);
    }
  } finally { polling = false; }
}
async function exclusive(fn) {
  if (busy || !online) return;
  busy = true;
  generation++;
  lockControls();
  try { await fn(); } catch (e) { failure(e); }
  finally { busy = false; lockControls(); }
}
function act(action, loseReply = false) {
  return exclusive(async () => {
    if (!pending) {
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      const id = Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
      pending = {slot:active, base:account.slots[active-1].revision, request_id:id, action};
    }
    note();
    let result;
    try {
      result = await api("action", pending, loseReply);
    } catch (e) {
      if (!e.status || e.status >= 500) {
        // Retain this exact body only in memory. Never queue another action.
        note("No receipt arrived. The numbers shown are from before the request. Retry the same request to check the result.", true);
        try { await api("health"); connected(true); } catch { connected(false); }
        return;
      }
      pending = null;
      if (e.status === 409) showAccount(await api("saves"));
      throw e;
    }
    pending = null;
    showAccount(await api("saves"));
    const r = result.receipt;
    note(result.replay ? "Recovered receipt R" + r.revision + (r.action === "buy" ? ". Charged once. Balance after purchase was " + cash(r.zenny) + "." : ". The server applied this change once.")
                       : labels[r.action] + " · Receipt R" + r.revision + " recorded.");
  });
}
$("register").onclick = () => setMode("register");
$("login").onclick = () => setMode("login");
$("form").onsubmit = (e) => {
  e.preventDefault();
  exclusive(async () => {
    authError();
    const body = {name:$("user").value.trim(), password:$("password").value};
    $("password").value = "";
    token = (await api(mode, body)).token;
    showAccount(await api("saves"));
  });
};
$("logout").onclick = () => exclusive(async () => { await api("logout", {}); leave(); });
for (const cmd of ["create","travel","drop","buy"]) $(cmd).onclick = () => act(cmd);
$("interrupt").onclick = () => act("buy", true);
$("retry").onclick = () => { if (pending) act(pending.action); };
poll();
setInterval(poll, 3000);
