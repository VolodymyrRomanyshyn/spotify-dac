// Wi-Fi and hotspot. A screen of the app (Settings > Wi-Fi), and the whole of network.html, the setup page a phone
// opens when it joins the hotspot. That page has only common.js and style.css, so nothing else may be used here.
// Where a guest of the hotspot finds the box. Every name leads there, but its number at home does not.
function hotspotAddresses(host) {
  return (/^[\d.]+$/.test(host) ? [] : ["http://" + host]).concat("http://10.42.0.1");
}
const networkScreen = (function () {
  // what the Pi reported last
  const state = { mode: null, current: null, hotspot: { on: false, name: "device" }, saved: [], nearby: [] };
  let host = null, failed = null, scanning = false, scanNote = "", scanBad = false, joining = null, scannedAt = 0;

  // ---- drawing: the state changes only after an action, so everything is drawn again each time ----
  function connection() {
    const h = state.hotspot;
    if (state.mode === "hotspot") return ["hotspot", "Hotspot is on", "Not on a Wi-Fi network. Choose one below to leave hotspot mode.", "warning"];
    if (state.mode === "ethernet") return ["cable", "Connected by cable", "You can also save a Wi-Fi network. The cable keeps working.", "ok"];
    if (state.mode === "none") return ["offline", "Not connected", h.allowed ? "The hotspot starts by itself after a moment." : "Choose a network below.", "error"];
    return ["wifi", state.current || "Wi-Fi", "Connected", "ok"];
  }
  function savedGroup() {
    if (!state.saved.length) return group("My networks", [el("p", "empty", "Nothing saved yet. Choose a network below.")]);
    return group("My networks", state.saved.map(function (name, index) {
      const row = el("button", "row");
      row.type = "button";
      const on = name === state.current;
      row.append(el("span", "row-number", String(index + 1)), rowText(name, joining === name ? "Connecting..." : on ? "Connected" : index === 0 ? "First choice" : null));
      if (on) row.append(icon("check", 22));
      row.append(icon("more", 22));
      row.addEventListener("click", function () { showSaved(name); });
      return row;
    }), "The box joins the first network in this list that it can see.");
  }
  function nearbyGroup() {
    const rows = state.nearby.map(function (net) {
      const row = el("button", "row");
      row.type = "button";
      row.append(rowText(net.name, net.saved ? "Saved" : net.secure ? null : "Open, no password"));
      if (net.secure) { const lock = icon("lock", 18); lock.classList.add("dim"); row.append(lock); }
      row.append(signalBars(net.signal));
      row.setAttribute("aria-label", net.name + ", " + (net.secure ? "secured" : "open") + (net.saved ? ", saved" : ""));
      row.addEventListener("click", function () { if (net.saved) showSaved(net.name); else join(net); });
      return row;
    });
    const box = group("Networks nearby", rows.length ? rows : [el("p", "empty", scanning ? "Looking for networks..." : "No networks found.")]);
    const again = textButton(scanning ? "Scanning..." : "Scan again", scan, "text-btn");
    again.disabled = scanning;
    const head = el("div", "group-head");
    box.firstChild.before(head);
    head.append(box.querySelector(".group-title"), again);
    const note = el("p", "group-note" + (scanBad ? " bad" : ""), scanNote);
    note.setAttribute("role", "status");
    box.append(note);
    return box;
  }
  function hotspotGroup() {
    const h = state.hotspot, allowed = !!h.allowed;
    const allow = switchRow("Allow the hotspot", null, setAllowed);
    allow.setOn(allowed);
    const rows = [allow];
    if (allowed) {
      const toggle = el("button", "row action");
      toggle.type = "button";
      toggle.append(rowText(h.on ? "Turn off the hotspot" : "Turn on the hotspot now"));
      toggle.addEventListener("click", toggleHotspot);
      rows.push(toggle);
    }
    // the password can also be set while the hotspot is not allowed: allowing it needs one first
    const password = el("button", "row action");
    password.type = "button";
    password.append(rowText(h.has_password === false ? "Set the hotspot password" : "Change the hotspot password"));
    password.addEventListener("click", changePassword);
    if (allowed || h.has_password === false) rows.push(password);
    return group("Hotspot", rows, !allowed ? "The box will not start a hotspot, even with no network or with the reset button."
      : h.on ? "Running now. Join \"" + h.name + "\" on your phone to reach the box."
      : "It starts by itself when there is no network, so that you can always reach the box.");
  }
  function draw() {
    if (!host) return;
    if (state.mode === null) {
      host.replaceChildren(el("p", "empty", failed ? "Cannot reach the Pi (" + failed + ")." : "Reading the Wi-Fi state..."));
      if (failed) host.append(textButton("Try again", start, "btn main"));
      return;
    }
    const [name, title, text, tone] = connection();
    const hero = el("div", "status-hero " + tone);
    hero.append(icon(name, 28), rowText(title, text));
    // without a network, choosing one comes first
    const lists = state.mode === "hotspot" || state.mode === "none" ? [nearbyGroup(), savedGroup()] : [savedGroup(), nearbyGroup()];
    host.replaceChildren(hero, ...lists, hotspotGroup());
  }

  // ---- talking to the Pi ----
  async function load() {
    try {
      const data = await api("/api/network");
      Object.assign(state, { mode: data.mode, current: data.current, hotspot: data.hotspot, saved: data.saved || [], nearby: data.nearby || state.nearby });
      failed = null;
    } catch (err) { failed = err.message; }
    draw();
    return !failed;
  }
  async function scan() {
    if (scanning) return;
    scanning = true; scanBad = false; scanNote = "";
    draw();
    try {
      state.nearby = (await api("/api/network/scan", { method: "POST" })).nearby || [];
      scannedAt = Date.now();
    } catch (err) { scanBad = true; scanNote = err.message; }
    scanning = false;
    draw();
  }

  // ---- saved networks ----
  function showSaved(name) {
    const index = state.saved.indexOf(name), on = name === state.current;
    openSheet(name, [
      { label: on ? "Connected" : "Connect", icon: "wifi", disabled: on, run() { connect(name); } },
      { label: "Move up", icon: "up", disabled: index <= 0, run() { move(name, "up"); } },
      { label: "Move down", icon: "down", disabled: index === state.saved.length - 1, run() { move(name, "down"); } },
      { label: "Forget this network", icon: "trash", danger: true, run() { forget(name); } },
    ]);
  }
  // the list changes at once; the Pi confirms the order in the background
  async function move(name, direction) {
    const order = state.saved.slice(), index = order.indexOf(name), target = direction === "up" ? index - 1 : index + 1;
    if (index < 0 || target < 0 || target >= order.length) return;
    order[index] = order[target];
    order[target] = name;
    state.saved = order;
    draw();
    try {
      state.saved = (await api("/api/network/move", { body: { name, direction } })).saved;
      draw();
    } catch (err) { toast(err.message, "bad"); await load(); }
  }
  async function connect(name) {
    joining = name;
    draw();
    try {
      toast("Connected to " + (await api("/api/network/switch", { body: { name } })).current);
    } catch (err) { toast(err.message, "bad"); }
    joining = null;
    await load();
  }
  async function forget(name) {
    if (!await confirmAction("Forget this network?", "The box will not join \"" + name + "\" any more, and its password is deleted."
      + (name === state.current ? " It is connected to it now, so you may lose the connection to the box." : ""), "Forget", true)) return;
    try { await api("/api/network/forget", { body: { name } }); } catch (err) { toast(err.message, "bad"); }
    await load();
  }
  // Save: the Pi tries the password on the network. If it is accepted, the network is saved and joined.
  function join(net) {
    const password = field("Password", { type: "password", maxlength: 63, autocomplete: "off" }, "8 to 63 characters.");
    openForm({
      title: net.name, saveLabel: "Join", busyText: "Connecting, this can take up to 30 seconds...",
      note: net.secure ? "Enter the password for this network. The box tries it and then stays on this network."
        : "This network is open, no password needed. The box joins it now.",
      fields: net.secure ? [password, showPassword([password])] : [],
      async save() {
        const value = net.secure ? password.input.value : null;
        if (net.secure && (value.length < 8 || value.length > 63)) throw new Error("The password must be 8 to 63 characters.");
        const result = await api("/api/network/save", { body: { name: net.name, password: value } });
        toast(result.hotspot ? "Saved" : "Connected to " + net.name);
        load().then(scan);
      },
    });
  }

  // ---- hotspot ----
  async function setAllowed(allowed) {
    if (!allowed && !await confirmAction("Turn off the hotspot?",
      "The hotspot will stop, and the box will not start one by itself or with the reset button. If the box has no network, you will reach it only by its home address.",
      "Turn off", true)) return false;
    state.hotspot = await api("/api/network/hotspot-allowed", { body: { allowed } });
    draw();
    return true;
  }
  async function toggleHotspot() {
    const on = !state.hotspot.on, name = state.hotspot.name;
    if (!await confirmAction(on ? "Turn on the hotspot?" : "Turn off the hotspot?",
      on ? "This box will leave your home Wi-Fi and start the hotspot \"" + name + "\". Your phone must join that network to reach it."
        : "This box will stop the hotspot. If it has no home Wi-Fi or cable, it cannot be reached until one is connected.",
      on ? "Turn on" : "Turn off")) return;
    try {
      await api("/api/network/hotspot", { body: { on } });
      if (on) {
        showInfo("The hotspot is starting", [
          "Wait about 10 seconds, then on your phone join the Wi-Fi network \"" + name + "\".",
          "Use the hotspot password you set on this screen.",
          "The Wi-Fi page of the box opens by itself. If not, open:",
          ...hotspotAddresses(location.hostname),
        ]);
      } else toast("Hotspot off");
      setTimeout(load, on ? 8000 : 0);
    } catch (err) { toast(err.message, "bad"); }
  }
  function changePassword() {
    const attributes = { type: "password", maxlength: 63, autocomplete: "new-password" };
    const first = field("New password", attributes, "8 to 63 characters.");
    const second = field("Repeat the new password", attributes);
    openForm({
      title: "Hotspot password", fields: [first, second, showPassword([first, second])],
      note: state.hotspot.on ? "The hotspot restarts with the new password, so your phone must join it again." : "It is used the next time the hotspot starts.",
      async save() {
        const value = first.input.value;
        if (value.length < 8 || value.length > 63) throw new Error("The password must be 8 to 63 characters.");
        if (value !== second.input.value) throw new Error("The two passwords do not match.");
        state.hotspot = await api("/api/network/hotspot-password", { body: { password: value } });
        toast("Hotspot password changed");
        draw();
      },
    });
  }

  // the screen appears with what the Pi knows already; the scan runs after it
  async function start() {
    failed = null;
    draw();
    if (await load() && Date.now() - scannedAt > 60000) scan();
  }
  return {
    title: "Wi-Fi and hotspot",
    show(box) { host = box; start(); },
    hide() { host = null; },
  };
})();

const setupPage = document.getElementById("wifi-setup");
if (setupPage) networkScreen.show(setupPage);
