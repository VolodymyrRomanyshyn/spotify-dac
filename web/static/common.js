// Shared by the app and by the separate hotspot setup page: theme, API helper, icons, dialogs and small DOM helpers.
// Loaded in <head>, so the theme and the accent colour are there before the page is drawn.

// ---- small storage that also works in private mode ----
const store = {
  get(key) { try { return localStorage.getItem(key); } catch (e) { return null; } },
  set(key, value) {
    try { if (value === null) localStorage.removeItem(key); else localStorage.setItem(key, value); } catch (e) { /* not kept */ }
  },
};

// ---- theme: "light", "dark", or null to follow the system ----
const theme = (function () {
  const root = document.documentElement;
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  function choice() { const saved = store.get("theme"); return saved === "light" || saved === "dark" ? saved : null; }
  function apply() {
    const chosen = choice();
    const dark = chosen ? chosen === "dark" : system.matches;
    root.setAttribute("data-theme", dark ? "dark" : "light");
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#0f1215" : "#f2f3f5");
  }
  function setAccent(light, dark) {
    if (light) root.style.setProperty("--accent-light", light);
    if (dark) root.style.setProperty("--accent-dark", dark);
    if (light && dark) store.set("accent", light + " " + dark);
  }
  system.addEventListener("change", apply);
  apply();
  setAccent(...(store.get("accent") || "").split(" "));
  return { choice, setAccent, choose(value) { store.set("theme", value); apply(); } };
})();

// ---- the focus frame: only for people who move with the keyboard ----
// A dialog puts the focus on its first button, and Safari on the iPhone then draws a frame around it after a tap.
window.addEventListener("keydown", function (event) {
  if (event.key === "Tab" || event.key.startsWith("Arrow")) document.documentElement.setAttribute("data-keys", "");
}, true);
window.addEventListener("pointerdown", function () { document.documentElement.removeAttribute("data-keys"); }, true);

// ---- API: resolves with the "data" part, rejects with a readable message (and err.status) ----
// timeout: give up after this many milliseconds. Without it a request to a Pi that lost its power can wait for minutes.
async function api(path, options) {
  const { timeout, ...rest } = options || {};
  const opts = Object.assign({ cache: "no-store", credentials: "same-origin" }, rest);
  if (!timeout) return request(path, opts);
  const stopper = new AbortController();
  const timer = setTimeout(function () { stopper.abort(); }, timeout);
  try { return await request(path, Object.assign(opts, { signal: stopper.signal })); } finally { clearTimeout(timer); }
}
async function request(path, opts) {
  if (opts.body !== undefined) {
    opts.headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    opts.body = JSON.stringify(opts.body);
    opts.method = opts.method || "POST";
  }
  let response;
  try { response = await fetch(path, opts); } catch (e) { throw new Error("The Pi does not answer"); }
  let body = null;
  try { body = await response.json(); } catch (e) { body = null; }
  if (response.status === 401 && path !== "/api/login") window.dispatchEvent(new Event("signin-needed"));
  if (!response.ok || !body || !body.ok) {
    // some Wi-Fi answers carry their reason inside "data"
    const reason = body && (body.error || (body.data && body.data.error));
    const text = String(reason || "Request failed (" + response.status + ")");
    const err = new Error(text.charAt(0).toUpperCase() + text.slice(1));
    err.status = response.status;
    throw err;
  }
  return body.data;
}

// ---- DOM helpers ----
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}
function setText(node, text) { if (node.textContent !== text) node.textContent = text; }

// Icons are constant strings; nothing from the network goes through innerHTML.
const ICONS = {
  playing: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/><path d="M12 6.5a5.5 5.5 0 0 1 5.5 5.5"/>',
  radio: '<rect x="3" y="8" width="18" height="12" rx="2.5"/><path d="M7 8l10-4.5"/><circle cx="16" cy="14" r="2.5"/><path d="M6.5 12h4M6.5 16h4"/>',
  settings: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="2.75"/><circle cx="8" cy="17" r="2.75"/>',
  spotify: '<circle cx="12" cy="12" r="9.5"/><path d="M7 9.5c3-1 7-.8 10 1M7.8 12.8c2.6-.8 5.8-.6 8.2.8M8.6 15.8c2-.6 4.4-.4 6.2.6"/>',
  airplay: '<path d="M5 17h-.5A2.5 2.5 0 0 1 2 14.5v-9A2.5 2.5 0 0 1 4.5 3h15A2.5 2.5 0 0 1 22 5.5v9a2.5 2.5 0 0 1-2.5 2.5H19"/><path d="M12 15l5 6H7z" fill="currentColor"/>',
  prev: '<path d="M6 6h2v12H6zM20 6v12l-9-6z" fill="currentColor" stroke="none"/>',
  next: '<path d="M16 6h2v12h-2zM4 18V6l9 6z" fill="currentColor" stroke="none"/>',
  play: '<path d="M8 5v14l11-7z" fill="currentColor" stroke="none"/>',
  pause: '<path d="M6 5h4v14H6zM14 5h4v14h-4z" fill="currentColor" stroke="none"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="1.5" fill="currentColor" stroke="none"/>',
  power: '<path d="M12 3v8"/><path d="M6.4 6.4a8 8 0 1 0 11.2 0"/>',
  quiet: '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z"/><path d="M15.5 9.5a3.5 3.5 0 0 1 0 5"/>',
  loud: '<path d="M4 9.5v5h3.5L12 18.5v-13L7.5 9.5z"/><path d="M15.5 9.5a3.5 3.5 0 0 1 0 5M18 7a7 7 0 0 1 0 10"/>',
  queue: '<path d="M4 6h16M4 11h16M4 16h9"/><path d="M16 14.5v5l4-2.5z" fill="currentColor"/>',
  back: '<path d="M15 5l-7 7 7 7"/>',
  chevron: '<path d="M9 5l7 7-7 7"/>',
  more: '<circle cx="5" cy="12" r="1.6" fill="currentColor"/><circle cx="12" cy="12" r="1.6" fill="currentColor"/><circle cx="19" cy="12" r="1.6" fill="currentColor"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  down: '<path d="M12 5v14M6 13l6 6 6-6"/>',
  edit: '<path d="M4 20l1-4L16.5 4.5a2 2 0 0 1 3 3L8 19z"/>',
  trash: '<path d="M4 7h16M9 7V4.5h6V7M6.5 7l1 12.5h9l1-12.5"/>',
  drag: '<path d="M5 9h14M5 15h14"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2 6.3"/><path d="M20 4.5V11h-6.5"/>',
  status: '<path d="M3 12h4l2.5-7 5 14 2.5-7h4"/>',
  device: '<rect x="6" y="3" width="12" height="18" rx="2.5"/><circle cx="12" cy="14.5" r="3"/><path d="M12 7h.01"/>',
  look: '<circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/>',
  wifi: '<path d="M3 9.5a13 13 0 0 1 18 0M6 13a8.6 8.6 0 0 1 12 0M9 16.4a4.3 4.3 0 0 1 6 0"/><path d="M12 19.5h.01"/>',
  cable: '<rect x="4" y="4" width="16" height="12" rx="2"/><path d="M8 4v4M12 4v4M16 4v4M12 16v5"/>',
  hotspot: '<circle cx="12" cy="12" r="1.75" fill="currentColor"/><path d="M8.5 15.5a5 5 0 1 1 7 0M6 18.5a9 9 0 1 1 12 0"/>',
  offline: '<path d="M6 13a8.6 8.6 0 0 1 12 0M9 16.4a4.3 4.3 0 0 1 6 0"/><path d="M4 4l16 16"/>',
  lock: '<rect x="5.5" y="10.5" width="13" height="9.5" rx="2"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>',
  update: '<path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/>',
  chip: '<rect x="7" y="7" width="10" height="10" rx="1.5"/><path d="M10 3.5V7M14 3.5V7M10 17v3.5M14 17v3.5M3.5 10H7M3.5 14H7M17 10h3.5M17 14h3.5"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.5h.01"/>',
  outside: '<path d="M14 4h6v6M20 4l-9 9M18 14v4.5a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 4 18.5v-11A1.5 1.5 0 0 1 5.5 6H10"/>',
  signout: '<path d="M14 4h4.5A1.5 1.5 0 0 1 20 5.5v13a1.5 1.5 0 0 1-1.5 1.5H14M10 8l-4 4 4 4M6 12h9"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="M11 12l8-8M16 7l3 3"/>',
};
function icon(name, size) {
  const holder = el("span", "icon");
  holder.innerHTML = '<svg viewBox="0 0 24 24" width="' + (size || 24) + '" height="' + (size || 24) + '" aria-hidden="true" fill="none"' +
    ' stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + ICONS[name] + "</svg>";
  return holder.firstChild;
}
function iconButton(name, label, onClick, className, size) {
  const button = el("button", className || "icon-btn");
  button.type = "button";
  button.setAttribute("aria-label", label);
  button.title = label;
  button.append(icon(name, size));
  button.addEventListener("click", onClick);
  return button;
}
function textButton(label, onClick, className) {
  const button = el("button", className || "btn", label);
  button.type = "button";
  button.addEventListener("click", onClick);
  return button;
}

// Two letters for a station without a logo: the first letter of up to two words.
function initials(name) {
  return (name || "Radio").split(/\s+/).filter(Boolean).slice(0, 2).map(function (w) { return w.charAt(0).toUpperCase(); }).join("");
}
// A station's logo, or its initials when there is none or it does not load.
function stationThumb(station) {
  const thumb = el("span", "thumb");
  thumb.setAttribute("aria-hidden", "true");
  if (!station.logo) { thumb.textContent = initials(station.name); return thumb; }
  const image = el("img");
  image.loading = "lazy";
  image.alt = "";
  image.addEventListener("error", function () { thumb.replaceChildren(initials(station.name)); });
  image.src = station.logo;
  thumb.append(image);
  return thumb;
}
function badge(text, tone) { return el("span", "badge" + (tone ? " " + tone : ""), text); }
// signal strength as four bars
function signalBars(signal) {
  const level = signal >= 70 ? 4 : signal >= 50 ? 3 : signal >= 30 ? 2 : 1;
  const box = el("span", "signal");
  box.setAttribute("role", "img");
  box.setAttribute("aria-label", "signal " + level + " of 4");
  for (let i = 1; i <= 4; i++) box.append(el("i", i <= level ? "on" : ""));
  return box;
}

// ---- grouped lists, as in a phone's settings ----
function group(title, rows, note) {
  const box = el("section", "group");
  if (title) box.append(el("h2", "group-title", title));
  const list = el("div", "group-rows");
  list.append(...rows.filter(Boolean));
  box.append(list);
  if (note) box.append(typeof note === "string" ? el("p", "group-note", note) : note);
  return box;
}
// The text part of a row: a title, and a line below it.
function rowText(title, sub) {
  const text = el("span", "row-text");
  text.append(el("span", "row-title", title));
  if (sub) text.append(sub instanceof Node ? sub : el("span", "row-sub", sub));
  return text;
}
// An on/off switch row. onChange gets the wanted state and returns a promise; the switch waits for it.
function switchRow(title, sub, onChange) {
  const row = el("button", "row switch-row");
  row.type = "button";
  row.setAttribute("role", "switch");
  row.setAttribute("aria-checked", "false");
  row.append(rowText(title, sub), el("span", "switch"));
  row.isOn = function () { return row.getAttribute("aria-checked") === "true"; };
  row.setOn = function (on) { row.setAttribute("aria-checked", String(!!on)); };
  row.addEventListener("click", async function () {
    if (row.classList.contains("busy")) return;
    const before = row.isOn();
    row.setOn(!before);
    row.classList.add("busy");
    try {
      if (await onChange(!before) === false) row.setOn(before);
    } catch (err) {
      row.setOn(before);
      toast(err.message, "bad");
    } finally {
      row.classList.remove("busy");
    }
  });
  return row;
}

// ---- short messages above the tab bar ----
let toastTimer = null;
function toast(message, tone) {
  let box = document.getElementById("toast");
  if (!box) {
    box = el("div", "toast");
    box.id = "toast";
    box.setAttribute("role", "status");
    document.body.append(box);
  }
  // an open dialog covers the page, so the message goes on top of it
  (document.querySelector("dialog[open]") || document.body).append(box);
  box.className = "toast show " + (tone || "");
  box.textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(function () {
    box.classList.remove("show");
    document.body.append(box);
  }, tone === "bad" ? 6000 : 3000);
}

// ---- dialogs ----
// Every dialog is new: a closed one keeps its last answer, and Esc would then repeat it.
let dialogCount = 0;
function openDialog(className, title, content) {
  const dialog = el("dialog", className);
  const heading = el("h2", "dialog-title", title);
  heading.id = "dialog-title-" + (++dialogCount);
  dialog.setAttribute("aria-labelledby", heading.id);
  dialog.append(...content(heading, dialog));
  // a press on the dimmed page closes it, but only when the press also began there (not after selecting text)
  let began = false;
  dialog.addEventListener("pointerdown", function (e) { began = e.target === dialog; });
  dialog.addEventListener("click", function (e) { if (began && e.target === dialog && !dialog.classList.contains("form-sheet")) dialog.close(); });
  dialog.addEventListener("close", function () {
    const message = document.getElementById("toast");
    if (message && dialog.contains(message)) document.body.append(message);
    dialog.remove();
  });
  document.body.append(dialog);
  dialog.showModal();
  return dialog;
}

// A yes/no question. Resolves true only when the user presses the confirm button.
function confirmAction(title, text, okLabel, danger) {
  return new Promise(function (resolve) {
    let answer = false;
    const dialog = openDialog("alert", title, function (heading, box) {
      const message = el("p", "", text);
      message.id = heading.id + "-text";
      box.setAttribute("aria-describedby", message.id);
      const buttons = el("div", "alert-buttons");
      const cancel = textButton("Cancel", function () { dialog.close(); });
      const ok = textButton(okLabel, function () { answer = true; dialog.close(); }, danger ? "btn danger" : "btn main");
      (danger ? cancel : ok).autofocus = true;  // Enter must not delete anything by accident
      buttons.append(cancel, ok);
      return [heading, message, buttons];
    });
    dialog.addEventListener("close", function () { resolve(answer); });
  });
}
// A message with an OK button; the text may have several lines.
function showInfo(title, lines) {
  const dialog = openDialog("alert", title, function (heading) {
    const buttons = el("div", "alert-buttons");
    buttons.append(textButton("OK", function () { dialog.close(); }, "btn main"));
    return [heading, ...lines.map(function (line) { return el("p", "", line); }), buttons];
  });
}
// A list that slides up: content is a node, or a list of {label, icon, danger, disabled, run}.
function openSheet(title, content, head) {
  const dialog = openDialog("sheet", title, function (heading) {
    const bar = el("div", "sheet-head");
    if (head) bar.append(head);
    bar.append(heading, textButton("Done", function () { dialog.close(); }, "text-btn"));
    if (!Array.isArray(content)) return [bar, content];
    const rows = content.filter(Boolean).map(function (action) {
      const row = el("button", "row" + (action.danger ? " danger" : ""));
      row.type = "button";
      row.disabled = !!action.disabled;
      row.append(icon(action.icon), rowText(action.label));
      row.addEventListener("click", function () { dialog.close(); action.run(); });
      return row;
    });
    const list = el("div", "group-rows");
    list.append(...rows);
    return [bar, list];
  });
  return dialog;
}
// A form over the page: Cancel, title, Save. save() may throw: the message is shown and the form stays open.
function openForm(options) {
  const form = el("form", "sheet-form");
  const error = el("p", "form-error");
  error.setAttribute("role", "alert");
  const submit = el("button", "text-btn strong", options.saveLabel || "Save");
  submit.type = "submit";
  const dialog = openDialog("sheet form-sheet", options.title, function (heading) {
    const bar = el("div", "sheet-head");
    bar.append(textButton("Cancel", function () { dialog.close(); }, "text-btn"), heading, submit);
    form.append(bar, ...(options.note ? [el("p", "form-note", options.note)] : []), ...options.fields, error);
    return [form];
  });
  form.noValidate = true;
  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    error.className = "form-error";
    error.textContent = "";
    if (options.busyText) { error.classList.add("busy"); error.textContent = options.busyText; }
    try {
      await options.save();
      dialog.close();
    } catch (err) {
      error.className = "form-error";
      error.textContent = err.message;
    } finally {
      submit.disabled = false;
    }
  });
  const first = form.querySelector("input, textarea");
  if (first) first.focus();
  return dialog;
}
// A labelled input for openForm. Reads and writes through .input.
function field(label, attributes, hint) {
  const box = el("label", "field");
  const input = el(attributes.rows ? "textarea" : "input");
  Object.keys(attributes).forEach(function (name) {
    if (name === "value") input.value = attributes.value;
    else input.setAttribute(name, attributes[name]);
  });
  box.append(el("span", "field-label", label), input);
  if (hint) box.append(el("small", "", hint));
  box.input = input;
  return box;
}
// "Show password": reveals the given password fields.
function showPassword(fields) {
  const box = el("label", "check");
  const input = el("input");
  input.type = "checkbox";
  input.addEventListener("change", function () {
    fields.forEach(function (f) { f.input.type = input.checked ? "text" : "password"; });
  });
  box.append(input, el("span", "", fields.length > 1 ? "Show passwords" : "Show password"));
  return box;
}
// Where the key for Spotify comes from. For the setup, and for the form in Settings.
function soloistLink() {
  const link = el("a", "row link");
  link.href = "https://developer.spotify.com/dashboard/soloist";
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.append(icon("key", 24), rowText("Get your key from Spotify", "Sign in there, copy the key, and come back here"), icon("outside", 18));
  return link;
}
