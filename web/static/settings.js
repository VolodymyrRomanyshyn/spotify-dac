// The Settings tab: a list, and one screen for each part. On a phone the part opens over the list; on a wide screen
// both are side by side. Switches, colours and the volume are saved at once; text and numbers open a small form.
const settingsScreen = (function () {
  const listPane = document.getElementById("settings-list"), detailPane = document.getElementById("settings-detail");
  const wide = window.matchMedia("(min-width: 1000px)");
  let config = null;       // the answer of /api/config
  let part = null;         // {name, screen} that is open

  // ---- the saved settings ----
  async function loadConfig() { config = await api("/api/config"); return config; }
  // Saves the given keys, reads the settings back, and says what the box did.
  // keep: the part that is open is not drawn again, because the user still has a finger or the keyboard on it.
  async function saveConfig(values, quiet, keep) {
    const result = await api("/api/config", { body: values });
    await loadConfig();
    if (!keep && part && part.screen.drawConfig) part.screen.drawConfig(config);
    const applied = (result.applied || []).join(", ");
    if (!quiet || applied) toast("Saved" + (applied ? ": " + applied : ""));
    live.refresh();
  }
  function valueRow(title, value, edit) {
    const row = el("button", "row");
    row.type = "button";
    row.append(rowText(title), el("span", "row-value", value), icon("chevron", 18));
    row.addEventListener("click", edit);
    return row;
  }
  // A part that shows saved settings: reads them, then draws.
  function configPart(title, draw) {
    let host = null;
    function drawConfig(data) { if (host) host.replaceChildren(...draw(data)); }
    return {
      title, drawConfig,
      show(box) {
        host = box;
        if (config) drawConfig(config); else host.replaceChildren(el("p", "empty", "Loading..."));
        loadConfig().then(drawConfig).catch(function (err) { if (host) host.replaceChildren(el("p", "empty", "Cannot read the settings: " + err.message)); });
      },
      hide() { host = null; },
    };
  }

  // ---- Sources: Spotify, radio, AirPlay ----
  const SOURCES = [
    ["spotify", "SPOTIFY_ENABLED", "Spotify", function (v) { return v !== "no"; }],
    ["radio", "RADIO_ENABLED", "Internet radio", function (v) { return v !== "no"; }],
    ["airplay", "AIRPLAY_ENABLED", "AirPlay", function (v) { return v === "yes"; }],
  ];
  function spotifyState() {
    const soloist = live.state.status && live.state.status.soloist.api;
    if (!soloist) return "";
    return soloist.reachable ? (soloist.logged_in ? "Online" : "Not logged in: choose this speaker in the Spotify app") : "Offline";
  }
  const spotifySub = el("span", "row-sub");
  let installed = null;
  const sources = configPart("Sources", function (data) {
    const v = data.values;
    const on = {};
    SOURCES.forEach(function (s) { on[s[0]] = s[3](v[s[1]]); });
    setText(spotifySub, on.spotify ? spotifyState() : "Off");
    const subs = { spotify: spotifySub, radio: null, airplay: on.airplay ? "Turn it on or off on the Playing screen" : "Off" };
    const rows = SOURCES.filter(function (s) { return !installed || installed[s[0]] !== false; }).map(function (s) {
      const row = switchRow(s[2], subs[s[0]], async function (wanted) {
        // music stops when its source is turned off, so ask only then
        if (!wanted && live.playingSource() === s[0] && !await confirmAction("Turn off " + s[2] + "?", s[2] + " is in use now and stops.", "Turn off", true)) return false;
        await saveConfig({ [s[1]]: wanted ? "yes" : "no" }, true);
        return true;
      });
      row.setOn(on[s[0]]);
      return row;
    });
    const parts = [group(null, rows, "A source that is off is hidden in the app. At least one stays on.")];
    if (on.spotify && (!installed || installed.spotify !== false)) {
      parts.push(group("Spotify", [valueRow("API key", data.api_key_set ? "Saved" : "Not set", editKey)],
        data.api_key_set ? "The key is stored on the box and is never shown." : "Spotify starts after the key is set."));
    }
    return parts;
  });
  let statusTimer = null;
  const showSources = sources.show, hideSources = sources.hide;
  sources.show = function (box) {
    api("/api/features").then(function (f) { installed = f.installed; if (config) sources.drawConfig(config); }).catch(function () { /* all are shown */ });
    showSources(box);
    function ask() { if (!document.hidden && !live.listening()) live.refreshStatus(); }
    ask();
    statusTimer = setInterval(ask, 15000);
  };
  sources.hide = function () { clearInterval(statusTimer); hideSources(); };
  function editKey() {
    const key = field("API key", { type: "password", autocomplete: "off", maxlength: 200 });
    openForm({
      title: "Spotify API key", fields: [group(null, [soloistLink()]), key],
      note: "Paste the Soloist key from developer.spotify.com. It is saved on the box and is never shown again.",
      async save() {
        const value = key.input.value.trim();
        if (value.length < 8) throw new Error("The key has at least 8 characters.");
        await saveConfig({ SOLOIST_API_KEY: value });
      },
    });
  }

  // ---- Device: name and default volume ----
  const device = configPart("Name and volume", function (data) {
    const v = data.values, level = v.DEFAULT_VOLUME || "25";
    const slider = el("input", "slider"), value = el("span", "volume-value", level + "%"), box = el("div", "volume in-row");
    slider.type = "range"; slider.min = 0; slider.max = 100; slider.step = 1; slider.value = level;
    slider.setAttribute("aria-label", "Default volume");
    function show() { slider.style.setProperty("--fill", slider.value + "%"); setText(value, slider.value + "%"); }
    show();
    slider.addEventListener("input", show);
    slider.addEventListener("change", function () { saveConfig({ DEFAULT_VOLUME: slider.value }, false, true).catch(function (err) { toast(err.message, "bad"); }); });
    box.append(slider, value);
    return [
      group("Name", [valueRow("Device name", v.DEVICE_NAME || "", function () {
        const name = field("Device name", { value: v.DEVICE_NAME || "", maxlength: 32, autocomplete: "off", autocorrect: "off", spellcheck: "false" }, data.editable.DEVICE_NAME);
        openForm({
          title: "Device name", fields: [name], note: "Shown in the Spotify app, in AirPlay and here. Spotify restarts, so its music stops for a few seconds.",
          async save() {
            if (name.input.value !== v.DEVICE_NAME) { await saveConfig({ DEVICE_NAME: name.input.value }); await app.loadDevice(); }
          },
        });
      })]),
      group("Default volume", [box], "The level after every start of the box. It does not change the volume now."),
    ];
  });

  // ---- Appearance: light or dark (this phone or computer), and the accent colour (the box) ----
  const look = configPart("Appearance", function (data) {
    const accents = data.accents;  // name: [light, dark]
    const modes = el("div", "segments in-row");
    modes.setAttribute("role", "group");
    modes.setAttribute("aria-label", "Light or dark");
    [[null, "System"], ["light", "Light"], ["dark", "Dark"]].forEach(function (mode) {
      const button = textButton(mode[1], function () {
        theme.choose(mode[0]);
        Array.from(modes.children).forEach(function (b) { b.setAttribute("aria-pressed", String(b === button)); });
      }, "segment");
      button.setAttribute("aria-pressed", String(theme.choice() === mode[0]));
      modes.append(button);
    });
    const chosen = data.values.ACCENT_COLOR || "blue";
    const swatches = el("div", "swatches");
    swatches.setAttribute("role", "group");
    swatches.setAttribute("aria-label", "Accent colour");
    Object.keys(accents).forEach(function (name) {
      const label = name.charAt(0).toUpperCase() + name.slice(1);
      const button = textButton("", async function () {
        theme.setAccent(accents[name][0], accents[name][1]);
        try { await saveConfig({ ACCENT_COLOR: name }, true); } catch (err) {
          theme.setAccent(accents[chosen][0], accents[chosen][1]);
          toast(err.message, "bad");
        }
      }, "swatch");
      button.style.setProperty("--swatch-light", accents[name][0]);
      button.style.setProperty("--swatch-dark", accents[name][1]);
      button.setAttribute("aria-label", label);
      button.title = label;
      button.setAttribute("aria-pressed", String(name === chosen));
      if (name === chosen) button.append(icon("check", 22));
      swatches.append(button);
    });
    return [group("Light or dark", [modes], "Only on this phone or computer."), group("Accent colour", [swatches], "For everyone who uses this box.")];
  });

  // ---- Case and pins: saved together, because the pins are checked against each other ----
  const pins = (function () {
    let host = null, saved = null, draft = null, unsaved = false;
    const PINS = [["POWER_PIN", "power_pin", "Power switch"], ["RESET_PIN", "reset_pin", "Reset button"], ["LED_PIN", "led_pin", "Case LED"]];
    function read(data) {
      saved = data;
      draft = { case: data.case, fan_enabled: data.fan.enabled, fan_pin: String(data.fan.pin) };
      PINS.forEach(function (p) { draft[p[1]] = String(data.pins[p[0]]); });
    }
    function pinRow(label, key, changed) {
      const row = el("label", "row"), input = el("input", "pin");
      input.type = "text"; input.inputMode = "numeric"; input.maxLength = 2; input.value = draft[key];
      input.addEventListener("input", function () { draft[key] = input.value.trim(); changed(); });
      row.append(rowText(label), el("span", "row-value", "GPIO"), input);
      return row;
    }
    function draw() {
      if (!host) return;
      const before = JSON.stringify((read(saved), draft));
      const error = el("p", "form-error");
      error.setAttribute("role", "alert");
      const save = textButton("Save", async function () {
        const body = { case: draft.case, fan_enabled: draft.fan_enabled };
        const number = function (text) { return text === "" ? null : Number(text); };
        body.fan_pin = number(draft.fan_pin);
        if (draft.case === "nespi") PINS.forEach(function (p) { body[p[1]] = number(draft[p[1]]); });
        save.disabled = true;
        error.textContent = "";
        try {
          const result = await api("/api/hardware", { body });
          toast("Saved" + (result.restarted.length ? ": " + result.restarted.join(", ") : ""));
          saved = await api("/api/hardware");
          draw();
        } catch (err) { error.textContent = err.message; save.disabled = false; }
      }, "btn main wide");
      const form = el("div");
      function changed() { unsaved = JSON.stringify(draft) !== before; save.disabled = !unsaved; }
      function rows() {
        const cases = [["nespi", "RetroFlag NESPi Case+"], ["none", "No case"]].map(function (c) {
          const row = el("button", "row");
          row.type = "button";
          row.setAttribute("aria-pressed", String(draft.case === c[0]));
          row.append(rowText(c[1]));
          if (draft.case === c[0]) row.append(icon("check", 22));
          row.addEventListener("click", function () { draft.case = c[0]; rows(); changed(); });
          return row;
        });
        const fan = switchRow("Fan on a GPIO pin", null, async function (on) { draft.fan_enabled = on; rows(); changed(); });
        fan.setOn(draft.fan_enabled);
        form.replaceChildren(
          group("Case", cases),
          ...(draft.case === "nespi" ? [group("Case pins", PINS.map(function (p) { return pinRow(p[2], p[1], changed); }),
            "Power enable is GPIO " + saved.power_enable_pin + ". It is set by the installer, not here.")] : []),
          group("Fan", [fan, draft.fan_enabled ? pinRow("Fan", "fan_pin", changed) : null],
            saved.hat ? "The sound card uses GPIO " + saved.hat_pins.join(", ") + ", so those pins can't be used here." : null));
      }
      rows();
      changed();
      host.replaceChildren(form, save, error);
    }
    return {
      title: "Case and pins",
      show(box) {
        host = box;
        host.replaceChildren(el("p", "empty", "Loading..."));
        api("/api/hardware").then(function (data) { saved = data; draw(); })
          .catch(function (err) { if (host) host.replaceChildren(el("p", "empty", "Cannot read the settings: " + err.message)); });
      },
      hide() { host = null; unsaved = false; },
      busy() { return unsaved; },
    };
  })();

  // ---- the list ----
  const PARTS = { status: statusScreen, sources, device, look, wifi: networkScreen, updates: updatesScreen, pins, setup: backupScreen, about: aboutScreen };
  const links = {};
  function link(name, iconName, title, sub) {
    const row = el("a", "row link");
    row.href = "#/settings/" + name;
    row.append(icon(iconName, 24), rowText(title, sub), icon("chevron", 18));
    links[name] = row;
    return row;
  }
  const statusSub = el("span", "row-sub", "");
  const signOut = el("button", "row");
  signOut.type = "button";
  signOut.append(icon("signout", 24), rowText("Sign out"));
  signOut.addEventListener("click", async function () {
    try { await api("/api/logout", { method: "POST" }); location.reload(); } catch (err) { toast(err.message, "bad"); }
  });
  const signOutGroup = group(null, [signOut]);
  const listHead = el("header", "screen-head");
  listHead.append(el("h1", "", "Settings"));
  listPane.append(
    listHead,
    group(null, [link("status", "status", "Status", statusSub)]),
    group(null, [link("sources", "playing", "Sources", "Spotify, radio, AirPlay"), link("device", "device", "Name and volume", null), link("look", "look", "Appearance", null)]),
    group(null, [link("wifi", "wifi", "Wi-Fi and hotspot", null), link("updates", "update", "Updates", null), link("pins", "chip", "Case and pins", null),
      link("setup", "refresh", "Setup and backup", "Set up again, saved settings")]),
    group(null, [link("about", "info", "About", "Project, version, sound card")]),
    signOutGroup);

  function closePart() {
    if (!part) return;
    part.screen.hide();
    part = null;
  }
  function openPart(name) {
    if (part && part.name === name) return;
    closePart();
    const screen = PARTS[name];
    const head = el("header", "part-head"), body = el("div", "part-body");
    const back = el("a", "back");
    back.href = "#/settings";
    back.append(icon("back", 26), el("span", "", "Settings"));
    const heading = el("h1", "", screen.title);
    head.append(back, heading, screen.action ? screen.action() : el("span", "head-space"));
    detailPane.replaceChildren(head, body);
    detailPane.classList.remove("enter");
    void detailPane.offsetWidth;  // starts the animation again
    detailPane.classList.add("enter");
    part = { name, screen };
    screen.show(body);
  }

  let shown = false, address = "";
  function show(rest) {
    shown = true;
    address = PARTS[rest] ? rest : "";
    const name = address || (wide.matches ? "status" : null);  // a wide screen always has a part next to the list
    listPane.classList.toggle("covered", !!address);
    detailPane.hidden = !name;
    Object.keys(links).forEach(function (key) {
      links[key].classList.toggle("active", key === name);
      if (key === name) links[key].setAttribute("aria-current", "page"); else links[key].removeAttribute("aria-current");
    });
    if (name) openPart(name); else closePart();
    draw(live.state);
  }
  wide.addEventListener("change", function () { if (shown) show(address); });
  function draw(state) {
    setText(statusSub, statusScreen.summary(state.status).title);
    statusSub.className = "row-sub tone-" + (state.status ? state.status.overall : "");
    if (config && config.values.SPOTIFY_ENABLED !== "no") setText(spotifySub, spotifyState());
    if (part && part.screen.drawState) part.screen.drawState(state);
    signOutGroup.hidden = !(app.device && app.device.password);
  }

  return { show, draw, hide() { shown = false; closePart(); }, valueRow, loadConfig, saveConfig,
    busy() { return !!(part && part.screen === pins && pins.busy()); } };
})();
