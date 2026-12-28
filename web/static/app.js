// The frame of the app: tabs, screens, the mini player, sign-in, and the device's name and colour.
// A screen is an object with show(rest) and hide(); "rest" is what follows its name in the address (#/settings/wifi).
(function () {
  const $ = function (id) { return document.getElementById(id); };
  const screens = { playing: playingScreen, stations: stationsScreen, settings: settingsScreen, setup: setupScreen };
  const TABS = [["playing", "Playing", "playing"], ["stations", "Stations", "radio"], ["settings", "Settings", "settings"]];
  const scrolls = {};      // how far each screen was scrolled, by address
  let current = null;      // {name, rest, address}

  // ---- tabs: a bar at the bottom on a phone, a column at the side on wider screens ----
  const tabLinks = {};
  const brand = el("div", "brand");
  brand.append(el("span", "brand-name", store.get("deviceName") || "DAC"));
  $("tabs").append(brand);
  TABS.forEach(function (tab) {
    const link = el("a", "tab");
    link.href = "#/" + tab[0];
    link.append(icon(tab[2], 26), el("span", "", tab[1]));
    link.addEventListener("click", function (event) {
      // the open tab again: back to its first screen, or to the top
      if (!current || current.name !== tab[0]) return;
      event.preventDefault();
      if (current.rest) go(tab[0]); else window.scrollTo({ top: 0, behavior: "smooth" });
    });
    tabLinks[tab[0]] = link;
    $("tabs").append(link);
  });
  const warningDot = el("span", "tab-dot");
  warningDot.hidden = true;
  tabLinks.settings.append(warningDot);

  // ---- screens ----
  // replaces: the back button of the browser does not lead to the page that is open now
  function go(address, replaces) {
    if (!replaces) { location.hash = "#/" + address; return; }
    history.replaceState(null, "", "#/" + address);
    open();
  }
  function open() {
    if (signingIn) return;  // the app starts again after the sign-in
    let parts = location.hash.replace(/^#\/?/, "").split("/");
    if (app.device && app.device.setup && parts[0] !== "setup") {  // the box waits for its setup, whatever was asked for
      parts = ["setup"];
      history.replaceState(null, "", "#/setup");
    }
    let name = screens[parts[0]] ? parts[0] : "playing";
    if (name === "stations" && live.state.ready && !live.state.features.radio) name = "playing";
    const rest = name === parts[0] ? parts.slice(1).join("/") : "";
    const address = name + (rest ? "/" + rest : "");
    if (current && current.address === address) return;
    const before = current;
    if (before) {
      scrolls[before.address] = window.scrollY;
      if (before.name !== name) screens[before.name].hide();
    }
    current = { name, rest, address };
    Object.keys(screens).forEach(function (key) {
      $("view-" + key).hidden = key !== name;
      if (!tabLinks[key]) return;  // the setup has no tab
      tabLinks[key].classList.toggle("active", key === name);
      if (key === name) tabLinks[key].setAttribute("aria-current", "page"); else tabLinks[key].removeAttribute("aria-current");
    });
    document.body.dataset.view = name;
    live.setFast(name === "playing");
    screens[name].show(rest);
    // a screen that opens from a list starts at the top; everything else is where the user left it
    const deeper = before && before.name === name && rest && !before.rest;
    window.scrollTo(0, deeper ? 0 : scrolls[address] || 0);
    drawMini();
  }

  // ---- mini player: what plays, on every tab but Playing ----
  const mini = $("mini");
  let miniKey = null;
  function drawMini() {
    const state = live.state;
    const source = live.playingSource() || state.lastActive;
    const view = source && state.features[source] ? live.describe(source) : null;
    mini.hidden = !view || !current || current.name === "playing" || current.name === "setup";
    document.body.classList.toggle("has-mini", !mini.hidden);
    if (mini.hidden) { miniKey = null; return; }
    const key = JSON.stringify([view.source, view.title, view.sub, view.cover, view.station && view.station.id, view.action, view.playing, view.waiting]);
    if (key === miniKey) return;
    miniKey = key;
    const openPlayer = el("button", "mini-open");
    openPlayer.type = "button";
    openPlayer.setAttribute("aria-label", "Open the player: " + view.title);
    const thumb = view.source === "airplay" ? el("span", "thumb") : stationThumb({ name: view.title, logo: view.cover || (view.station && view.station.logo) });
    if (view.source === "airplay") thumb.append(icon("airplay", 24));
    openPlayer.append(thumb, rowText(view.title, view.sub));
    openPlayer.addEventListener("click", function () { live.setSource(view.source); go("playing"); });
    const names = { play: "Play", pause: "Pause", stop: "Stop", power: view.playing ? "Turn AirPlay off" : "Turn AirPlay on" };
    const button = view.action ? iconButton(view.action, names[view.action], function () { live.mainAction(view.source); }, "icon-btn", 28) : "";
    mini.replaceChildren(openPlayer, button);
  }

  // ---- while the box is not there ----
  // A box that said that it goes covers the page: nothing on it works now. A dialog, because it covers an open form too, which
  // is still there afterwards.
  const away = el("dialog", "away");
  const awayTitle = el("h1"), awayText = el("p");
  const awayBox = el("div", "away-box");
  awayBox.setAttribute("role", "status");
  awayTitle.id = "away-title";
  away.setAttribute("aria-labelledby", awayTitle.id);
  awayBox.append(icon("power", 48), awayTitle, awayText);
  away.append(awayBox);
  // Esc must not close it, nor the form under it. A browser may insist (the back button of a phone): then it opens again.
  away.addEventListener("keydown", function (event) { if (event.key === "Escape") event.preventDefault(); });
  away.addEventListener("cancel", function (event) { event.preventDefault(); });
  away.addEventListener("close", function () { drawAbsence(); });
  document.body.append(away);
  function drawAbsence() {
    if (signingIn) return;  // it would lie over the sign-in form
    // the setup says by itself that the box restarts
    const absence = setupScreen.works() ? null : live.absence(), covers = !!(absence && absence.title);
    $("offline").hidden = !absence || covers;
    if (absence && !covers) {
      setText($("offline"), absence.line);
      $("offline").classList.toggle("bad", !!absence.bad);
    }
    if (covers) {
      setText(awayTitle, absence.title);
      setText(awayText, absence.text);
      away.classList.toggle("busy", !!absence.busy);
    }
    if (covers && !away.open) away.showModal();
    if (!covers && away.open) away.close();
  }

  // ---- every change of the state ----
  live.onChange(function (state) {
    drawAbsence();
    tabLinks.stations.hidden = state.ready && !state.features.radio;
    if (current && current.name === "stations" && state.ready && !state.features.radio) go("playing");
    warningDot.hidden = !state.status || state.status.overall === "ok";
    if (current && screens[current.name].draw) screens[current.name].draw(state);
    drawMini();
  });

  // ---- the device: name, colour, password, and the version of these files ----
  let filesVersion = null;
  async function loadDevice() {
    try { showDevice(await api("/api/device")); } catch (err) { /* no answer: it is asked again */ }
  }
  function showDevice(device) {
    if (!setupScreen.chooses()) theme.setAccent(device.accent_light, device.accent_dark);
    store.set("deviceName", device.name);
    app.device = device;
    document.title = device.name;
    setText(brand.firstChild, device.name);
    if (current && screens[current.name].draw) screens[current.name].draw(live.state);
    if (device.setup && current && current.name !== "setup") open();
    // the box was updated while the app was open: take the new files, but not in the middle of something
    if (filesVersion && device.version !== filesVersion && !document.querySelector("dialog[open]") 
      && !setupScreen.chooses() && !updatesScreen.busy() && !stationsScreen.busy() && !settingsScreen.busy()) location.reload();
    filesVersion = filesVersion || device.version;
  }

  // ---- sign-in: shown when the box asks for the password ----
  let signingIn = false;
  function showSignIn() {
    if (signingIn) return;
    signingIn = true;
    live.stop();
    document.querySelectorAll("dialog[open]").forEach(function (dialog) { dialog.close(); });
    const form = el("form", "signin");
    const password = field("Password", { type: "password", autocomplete: "current-password", required: "" });
    // The box has only a password, but an iPhone does not save one without a username, and asks for it. Not "display: none":
    // Safari does not look at a field that is not there.
    const username = el("input", "for-passwords");
    Object.entries({ type: "text", name: "username", autocomplete: "username", readonly: "", tabindex: "-1", "aria-hidden": "true" })
      .forEach(function (pair) { username.setAttribute(pair[0], pair[1]); });
    username.value = location.hostname.replace(/\.local$/, "");
    const error = el("p", "form-error");
    error.setAttribute("role", "alert");
    const submit = el("button", "btn main wide", "Sign in");
    submit.type = "submit";
    form.append(icon("lock", 40), el("h1", "", store.get("deviceName") || "DAC"), username, password, showPassword([password]), submit, error);
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      setText(submit, "Signing in...");
      error.textContent = "";
      try {
        await api("/api/login", { body: { password: password.input.value } });
        location.reload();  // starts again on the same screen
      } catch (err) {
        error.textContent = err.message;
        password.input.value = "";
        password.input.focus();
        setText(submit, "Sign in");
        submit.disabled = false;
      }
    });
    document.body.className = "signed-out";
    delete document.body.dataset.view;  // the player does not scroll, but this form must on a low screen
    document.body.append(form);
    password.input.focus();
  }
  window.addEventListener("signin-needed", async function () { if (!await setupScreen.signIn()) showSignIn(); });

  window.app = { go, device: null, loadDevice };

  // ---- start ----
  // the address of a page of the old interface (server.py sends them here)
  const oldPage = new URLSearchParams(location.search).get("page");
  if (oldPage) {
    const target = { radio: "stations", status: "settings/status", network: "settings/wifi",
      settings: location.hash === "#updates" ? "settings/updates" : "settings" }[oldPage] || "playing";
    history.replaceState(null, "", "/#/" + target);
  }
  history.scrollRestoration = "manual";
  window.addEventListener("hashchange", open);
  live.onDevice(showDevice);
  live.start();
  // a browser that has never seen the box waits for the first answer: it may be a new box, which opens with the setup
  if (store.get("deviceName")) { open(); loadDevice(); } else loadDevice().then(open);
  live.loadStations();
  // the box tells it by itself. Then only a new version is looked at again, which waits for the end of what the user does
  setInterval(function () {
    if (document.hidden || signingIn) return;
    if (live.listening() && app.device) showDevice(app.device); else loadDevice();
  }, 60000);
})();
