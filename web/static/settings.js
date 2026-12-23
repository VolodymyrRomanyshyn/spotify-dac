// Settings page: General (Spotify, radio, device name, key, volume, colour), GPIO and Updates.
(function () {
  const $ = function (id) { return document.getElementById(id); };
  let loaded = {};          // settings as saved on the device
  let configLoaded = false; // true once the saved settings have arrived
  let hardware = null;      // GPIO settings as saved on the device

  function showError(target, err) { target.textContent = err.message || String(err); }

  // ---- LED toggle buttons ----
  function isOn(button) { return button.getAttribute("aria-pressed") === "true"; }
  function setOn(button, on) {
    button.setAttribute("aria-pressed", String(on));
    button.querySelector(".state").textContent = on ? "On" : "Off";
  }
  // a source that is not installed never shows its fields (see data-installed in settings.html)
  function showSpotifyFields() {
    const on = isOn($("toggle-spotify"));
    const installed = !(window.features && window.features.installed && window.features.installed.spotify === false);
    $("spotify-fields").hidden = !on || !installed;
    document.querySelectorAll('[data-feature="spotify"]').forEach(function (el) { el.hidden = !on; });
  }

  // ---- AirPlay: whether the receiver runs ----
  async function refreshAirplayStatus() {
    if (!configLoaded) return;  // the saved settings are not known yet: show nothing rather than "change not saved"
    const el = $("airplay-status");
    if (isOn($("toggle-airplay")) !== (loaded.AIRPLAY_ENABLED === "yes")) {
      el.textContent = "change not saved";
      el.className = "status warn";
      return;
    }
    if (!isOn($("toggle-airplay"))) { el.textContent = "off"; el.className = "status off"; return; }
    try {
      await api("/api/airplay");
      el.textContent = "enabled: turn it on or off on Home"; el.className = "status ok";
    } catch (err) { el.textContent = "unknown"; el.className = "status off"; }
  }

  // ---- Spotify: online status and the API key (set in a popup) ----
  function setKeyState(set) {
    const el = $("key-state");
    el.textContent = set ? "saved" : "not set";
    el.className = "status " + (set ? "ok" : "bad");
  }
  // The status shows the saved state. While the switch differs from it, the change is not saved yet.
  async function refreshSpotifyStatus() {
    if (!configLoaded) return;  // the saved settings are not known yet: show nothing rather than "change not saved"
    const el = $("spotify-status");
    if (isOn($("toggle-spotify")) !== (loaded.SPOTIFY_ENABLED !== "no")) {
      el.textContent = "change not saved";
      el.className = "status warn";
      return;
    }
    if (!isOn($("toggle-spotify"))) {
      el.textContent = "off";
      el.className = "status off";
      return;
    }
    try {
      const status = await api("/api/status");
      const sp = status.soloist.api;
      if (sp.reachable && sp.logged_in) { el.textContent = "online"; el.className = "status ok"; }
      else if (sp.reachable) { el.textContent = "not logged in"; el.className = "status warn"; }
      else { el.textContent = "offline"; el.className = "status bad"; }
    } catch (err) {
      el.textContent = "unknown";
      el.className = "status off";
    }
  }

  // ---- accent colour swatches: the page colour changes after Save general ----
  function chosenAccent() {
    const pressed = document.querySelector("#accent-swatches [aria-pressed='true']");
    return pressed ? pressed.dataset.name : "blue";
  }
  function selectAccent(name) {
    document.querySelectorAll("#accent-swatches [data-name]").forEach(function (b) {
      b.setAttribute("aria-pressed", String(b.dataset.name === name));
    });
    const pressed = document.querySelector("#accent-swatches [aria-pressed='true']");
    if (pressed) $("accent-name").textContent = pressed.dataset.name.charAt(0).toUpperCase() + pressed.dataset.name.slice(1);
  }
  function applyAccent() {
    const pressed = document.querySelector("#accent-swatches [aria-pressed='true']");
    if (!pressed) return;
    document.documentElement.style.setProperty("--accent-light", pressed.dataset.light);
    document.documentElement.style.setProperty("--accent-dark", pressed.dataset.dark);
  }

  // ---- loading ----
  async function loadConfig() {
    const data = await api("/api/config");
    loaded = data.values;
    $("DEVICE_NAME").value = loaded.DEVICE_NAME || "";
    $("DEFAULT_VOLUME").value = loaded.DEFAULT_VOLUME || "";
    $("SOLOIST_UPDATE_AFTER_DAYS").value = loaded.SOLOIST_UPDATE_AFTER_DAYS || "";
    $("APT_UPGRADE_AFTER_DAYS").value = loaded.APT_UPGRADE_AFTER_DAYS || "";
    setOn($("toggle-spotify"), loaded.SPOTIFY_ENABLED !== "no");
    setOn($("toggle-radio"), loaded.RADIO_ENABLED !== "no");
    setOn($("toggle-airplay"), loaded.AIRPLAY_ENABLED === "yes");
    setKeyState(data.api_key_set);
    selectAccent(loaded.ACCENT_COLOR || "blue");
    showSpotifyFields();
    document.querySelectorAll("[data-hint]").forEach(function (hint) {
      const key = hint.getAttribute("data-hint");
      if (data.editable[key]) hint.textContent = data.editable[key];
    });
    // only now do the switches show the saved state, so the status can be compared with it
    configLoaded = true;
    refreshSpotifyStatus();
    refreshAirplayStatus();
  }

  async function loadHardware() {
    hardware = await api("/api/hardware");
    $("case").value = hardware.case;
    $("power_pin").value = hardware.pins.POWER_PIN;
    $("reset_pin").value = hardware.pins.RESET_PIN;
    $("led_pin").value = hardware.pins.LED_PIN;
    $("power_enable_pin").textContent = hardware.power_enable_pin;
    setOn($("fan_enabled"), hardware.fan.enabled);
    $("fan_pin").value = hardware.fan.pin;
    $("hat-note").textContent = hardware.hat
      ? "The IQaudIO HAT uses GPIO " + hardware.hat_pins.join(", ") + ", so those pins can't be used here."
      : "";
    showGpioFields();
  }
  function showGpioFields() {
    $("nespi-only").hidden = $("case").value !== "nespi";
    $("fan-pin-field").hidden = !isOn($("fan_enabled"));
  }

  // ---- saving ----
  function pinValue(id) {
    const text = $(id).value.trim();
    return text === "" ? null : Number(text);
  }

  async function saveGeneral() {
    const status = $("general-status");
    const body = {};
    const spotifyOn = isOn($("toggle-spotify"));
    const radioOn = isOn($("toggle-radio"));
    if (spotifyOn !== (loaded.SPOTIFY_ENABLED !== "no")) body.SPOTIFY_ENABLED = spotifyOn ? "yes" : "no";
    if (radioOn !== (loaded.RADIO_ENABLED !== "no")) body.RADIO_ENABLED = radioOn ? "yes" : "no";
    const airplayOn = isOn($("toggle-airplay"));
    if (airplayOn !== (loaded.AIRPLAY_ENABLED === "yes")) body.AIRPLAY_ENABLED = airplayOn ? "yes" : "no";
    if (spotifyOn && $("DEVICE_NAME").value !== (loaded.DEVICE_NAME || "")) body.DEVICE_NAME = $("DEVICE_NAME").value;
    if ($("DEFAULT_VOLUME").value !== String(loaded.DEFAULT_VOLUME || "")) body.DEFAULT_VOLUME = $("DEFAULT_VOLUME").value;
    if (chosenAccent() !== (loaded.ACCENT_COLOR || "blue")) body.ACCENT_COLOR = chosenAccent();
    if (!Object.keys(body).length) {
      status.textContent = "Nothing changed.";
      return;
    }
    $("save-general").disabled = true;
    try {
      const result = await api("/api/config", { body: body });
      applyAccent();
      await loadConfig();
      status.textContent = "Saved" + (result.applied && result.applied.length ? ": " + result.applied.join(", ") : "") + ".";
    } catch (err) {
      showError(status, err);
    } finally {
      $("save-general").disabled = false;
    }
  }

  async function saveGpio() {
    const status = $("gpio-status");
    const body = {
      case: $("case").value,
      fan_enabled: isOn($("fan_enabled")),
      fan_pin: pinValue("fan_pin"),
    };
    if ($("case").value === "nespi") {
      body.power_pin = pinValue("power_pin");
      body.reset_pin = pinValue("reset_pin");
      body.led_pin = pinValue("led_pin");
    }
    $("save-gpio").disabled = true;
    try {
      const result = await api("/api/hardware", { body: body });
      await loadHardware();
      status.textContent = result.restarted && result.restarted.length
        ? "Saved. Applied: " + result.restarted.join(", ") + "."
        : "Saved.";
    } catch (err) {
      showError(status, err);
    } finally {
      $("save-gpio").disabled = false;
    }
  }

  async function saveUpdates() {
    const status = $("updates-status");
    const body = {};
    ["SOLOIST_UPDATE_AFTER_DAYS", "APT_UPGRADE_AFTER_DAYS"].forEach(function (key) {
      if ($(key).value !== String(loaded[key] || "")) body[key] = $(key).value;
    });
    if (!Object.keys(body).length) {
      status.textContent = "Nothing changed.";
      return;
    }
    $("save-updates").disabled = true;
    try {
      await api("/api/config", { body: body });
      await loadConfig();
      status.textContent = "Saved.";
    } catch (err) {
      showError(status, err);
    } finally {
      $("save-updates").disabled = false;
    }
  }

  // ---- updates: Soloist and the code from GitHub show their state the same way ----
  // view: {text, tone, detail, busy, update}. "update" is the label of the update button, or null to hide it.
  function drawUpdate(name, view) {
    const status = $(name + "-status");
    if (status.textContent !== view.text) status.textContent = view.text;  // unchanged text is not read aloud again
    status.className = "update-state " + view.tone;
    $(name + "-detail").textContent = view.detail;
    $(name + "-progress").hidden = !view.busy;
    $(name + "-check").disabled = view.busy;
    $(name + "-update").hidden = !view.update;
    if (view.update) $(name + "-update").textContent = view.update;
  }
  function when(seconds) {
    return new Date(seconds * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  // ---- Soloist: shown only when Spotify is on and Soloist is installed ----
  const SOLOIST_STAGES = {
    download: "Downloading the new version...",
    install: "Installing the new version...",
    restart: "Restarting Soloist..."
  };
  let soloistTimer = null;
  let soloistStarted = false;  // an update was started or seen running on this page, and its result is awaited

  function version(number) { return number ? "Soloist " + number : "Soloist"; }

  function soloistView(info) {
    const last = info.last_update;
    const newer = info.check === "newer";
    const installed = "Installed: " + (info.version || info.installed) + ".";
    if (info.updating) {
      return { text: SOLOIST_STAGES[info.stage] || "Starting the update...", tone: "", busy: true, update: null,
        detail: "Spotify stops for a few seconds when Soloist restarts. You can leave this page; the update continues." };
    }
    if (soloistStarted && !last) {
      return { text: "The update ended without a result.", tone: "warn", busy: false, update: null,
        detail: installed + " Check for updates to see whether it worked." };
    }
    // a result is the headline until the next check
    if (last && last.at >= (info.checked_at || 0)) {
      if (last.state === "failed") {
        return { text: "Update failed. " + (last.reason || ""), tone: "bad", busy: false, update: newer ? "Try again" : null,
          detail: installed + " Tried " + when(last.at) + "." };
      }
      if (last.state === "installed") {
        return { text: "Updated to " + version(last.to || info.version) + ".", tone: "ok", busy: false, update: null,
          detail: (last.from ? "Previous version: " + last.from + ". " : "") + "Finished " + when(last.at) + "." };
      }
    }
    if (newer) {
      return { text: (info.latest ? version(info.latest) : "A newer Soloist") + " is available.", tone: "warn", busy: false,
        update: info.latest ? "Update to " + info.latest : "Update Soloist",
        detail: installed + " Spotify stops for a few seconds during the update." };
    }
    const checked = info.checked_at ? " Checked " + when(info.checked_at) + "." : "";
    if (info.check === "up-to-date") {
      return { text: "Soloist is up to date.", tone: "ok", busy: false, update: null, detail: installed + checked };
    }
    return { text: "Not checked for updates yet.", tone: "", busy: false, update: null, detail: installed };
  }

  // one refresh timer at a time: while an update runs, the page asks again every 2 seconds
  function followSoloist() {
    clearTimeout(soloistTimer);
    soloistTimer = setTimeout(loadSoloist, 2000);
  }

  function showSoloist(info) {
    $("soloist-block").hidden = !info.available && !info.updating;
    if (info.updating) soloistStarted = true;
    drawUpdate("soloist", soloistView(info));
    if (info.updating) followSoloist();
    else soloistStarted = false;
  }

  async function loadSoloist() {
    try {
      showSoloist(await api("/api/soloist"));
    } catch (err) {
      if (!soloistStarted) {
        $("soloist-block").hidden = true;  // the section stays hidden when Soloist cannot be asked
        return;
      }
      drawUpdate("soloist", { text: "Waiting for the Pi to answer...", tone: "warn", busy: true, update: null,
        detail: "The update continues on the Pi. This page shows the result when the Pi answers." });
      followSoloist();
    }
  }

  async function checkSoloist() {
    drawUpdate("soloist", { text: "Checking for a newer Soloist...", tone: "", busy: true, update: null, detail: "This can take a minute." });
    try {
      showSoloist(await api("/api/soloist/check", { body: {} }));
    } catch (err) {
      drawUpdate("soloist", { text: err.message || String(err), tone: "bad", busy: false, update: null, detail: "Nothing was changed." });
    }
  }

  async function updateSoloist() {
    const name = $("soloist-update").textContent.replace(/^Update to /, "Update to Soloist ");
    const sure = await confirmAction(name === "Try again" ? "Try the Soloist update again?" : name + "?",
      "Spotify stops playing for a few seconds while Soloist restarts. Your settings stay as they are.", "Update");
    if (!sure) return;
    drawUpdate("soloist", soloistView({ updating: true }));
    try {
      await api("/api/soloist/update", { body: {} });
      soloistStarted = true;
      followSoloist();
    } catch (err) {
      drawUpdate("soloist", { text: err.message || String(err), tone: "bad", busy: false, update: "Try again", detail: "Nothing was changed." });
    }
  }

  // ---- Code from GitHub ----
  const CODE_STAGES = {
    download: "Downloading the update...",
    check: "Checking that the new version starts...",
    install: "Installing the new files...",
    restart: "Restarting the web interface..."
  };
  const CODE_LOST_SECONDS = 90;     // a restart takes a few seconds; after this long something is wrong
  let codeTimer = null;
  let codeLostSince = null;

  // justChecked: GitHub has answered now; otherwise this is what the Pi knows from the last check
  function codeView(info, justChecked) {
    const last = info.last_update;
    if (info.error) return { text: info.error, tone: "bad", busy: false, update: null, detail: "" };
    const now = "Installed: " + info.current + " (" + info.branch + ").";
    const failed = last && last.state === "failed";
    // like every result, a failure is the headline until the next check: that one can have found a repaired version
    if (failed && info.update_available && !justChecked && last.at >= (info.checked_at || 0)) {
      return { text: "Update failed. " + (last.reason || ""), tone: "bad", busy: false, update: "Try again",
        detail: now + " Tried " + when(last.at) + "." };
    }
    if (info.update_available) {
      return { text: info.count === 1 ? "An update is available." : "An update with " + info.count + " changes is available.",
        tone: "warn", busy: false, update: "Update to " + info.latest,
        detail: now + (failed && last.to === info.latest ? " This version could not be installed before: " + (last.reason || "") : "") +
          " The web interface restarts during the update." };
    }
    // a result is the headline until the next check
    if (last && last.state === "installed" && !justChecked && last.at >= (info.checked_at || 0)) {
      return { text: "Updated to " + last.to + ".", tone: "ok", busy: false, update: null,
        detail: (last.from ? "Previous version: " + last.from + ". " : "") + "Finished " + when(last.at) + "." };
    }
    if (justChecked) return { text: "The web interface is up to date.", tone: "ok", busy: false, update: null, detail: now };
    if (info.checked_at) {
      return { text: "Up to date at the last check.", tone: "", busy: false, update: null, detail: now + " Checked " + when(info.checked_at) + "." };
    }
    return { text: "Not checked for updates yet.", tone: "", busy: false, update: null, detail: now };
  }

  // the list is folded until the user opens it: it can be long, and the buttons are below it
  function drawCommits(info) {
    const rows = (info.update_available ? info.commits || [] : []).map(function (subject) {
      const item = document.createElement("li");
      item.textContent = subject;
      return item;
    });
    if (rows.length && info.count > rows.length) {
      const more = document.createElement("li");
      more.textContent = "and " + (info.count - rows.length) + " more";
      rows.push(more);
    }
    $("code-commits").replaceChildren.apply($("code-commits"), rows);
    $("code-changes").open = false;
    $("code-changes").hidden = !rows.length;
    $("code-changes-title").textContent = "Show changes (" + (info.count || rows.length) + ")";
  }

  function showCodeProgress(info) {
    drawCommits({});
    $("code-installer").hidden = true;
    drawUpdate("code", { text: CODE_STAGES[info.stage] || "Starting the update...", tone: "", busy: true, update: null,
      detail: "This page reloads when the update is done." });
  }

  function followCode() {
    clearTimeout(codeTimer);
    codeTimer = setTimeout(pollCode, 1000);
  }

  // asks for the step until the update is over; the web service itself restarts on the way
  async function pollCode() {
    try {
      const info = await api("/api/code/status");
      codeLostSince = null;
      if (info.updating) {
        showCodeProgress(info);
        followCode();
      } else if (info.last_update && info.last_update.state === "failed") {
        const last = info.last_update;
        drawUpdate("code", { text: "Update failed. " + (last.reason || ""), tone: "bad", busy: false, update: "Try again",
          detail: "Installed: " + last.from + "." });
      } else {
        reloadUpdates();  // the new page files; the reloaded page shows the result
      }
    } catch (err) {
      if (err.message === "sign in required") { reloadUpdates(); return; }  // the restart ended the session
      codeLostSince = codeLostSince || Date.now();
      if (Date.now() - codeLostSince > CODE_LOST_SECONDS * 1000) {
        drawUpdate("code", { text: "The web interface has not come back.", tone: "bad", busy: true, update: null,
          detail: "Restart the Pi, or check that this device is on the same network. This page keeps trying." });
      } else {
        showCodeProgress({ stage: "restart" });
      }
      followCode();
    }
  }

  function reloadUpdates() {
    history.replaceState(null, "", "#updates");  // come back to this section, not to the top
    window.location.reload();
  }

  function showCode(info, justChecked) {
    if (info.updating) {
      showCodeProgress(info);
      followCode();
      return;
    }
    drawUpdate("code", codeView(info, justChecked));
    drawCommits(info);
    $("code-command").textContent = "sudo bash " + info.source + "/install.sh";
    $("code-installer").hidden = !info.installer;
  }

  // when the page opens: what the Pi knows already, without asking GitHub
  async function loadCode() {
    try {
      showCode(await api("/api/code/status"), false);
    } catch (err) {
      drawUpdate("code", { text: err.message || String(err), tone: "bad", busy: false, update: null, detail: "" });
    }
  }

  async function checkCode() {
    drawCommits({});
    drawUpdate("code", { text: "Checking GitHub...", tone: "", busy: true, update: null, detail: "" });
    try {
      showCode(await api("/api/code/update"), true);
    } catch (err) {
      drawUpdate("code", { text: err.message || String(err), tone: "bad", busy: false, update: null, detail: "" });
    }
  }

  async function updateCode() {
    const sure = await confirmAction("Update the web interface?",
      "It restarts during the update, and this page reloads when it is done. Changes on this page that you have not saved are lost.",
      "Update");
    if (!sure) return;
    showCodeProgress({});
    try {
      await api("/api/code/update", { body: { confirm: true } });
      followCode();
    } catch (err) {
      drawUpdate("code", { text: err.message || String(err), tone: "bad", busy: false, update: "Try again", detail: "Nothing was changed." });
    }
  }

  // ---- wiring ----
  $("toggle-spotify").addEventListener("click", function () {
    setOn($("toggle-spotify"), !isOn($("toggle-spotify")));
    showSpotifyFields();
    refreshSpotifyStatus();
  });
  $("open-key").addEventListener("click", function () {
    $("key-input").value = "";
    $("key-error").textContent = "";
    $("key-dialog").showModal();
    $("key-input").focus();
  });
  $("key-cancel").addEventListener("click", function () { $("key-dialog").close(); });
  $("key-form").addEventListener("submit", function (e) {
    e.preventDefault();
    const value = $("key-input").value.trim();
    api("/api/config", { body: { SOLOIST_API_KEY: value } }).then(function () {
      $("key-dialog").close();
      $("general-status").textContent = "API key saved.";
      return loadConfig();
    }).then(refreshSpotifyStatus).catch(function (err) { showError($("key-error"), err); });
  });
  $("toggle-radio").addEventListener("click", function () { setOn($("toggle-radio"), !isOn($("toggle-radio"))); });
  $("toggle-airplay").addEventListener("click", function () { setOn($("toggle-airplay"), !isOn($("toggle-airplay"))); refreshAirplayStatus(); });
  $("fan_enabled").addEventListener("click", function () { setOn($("fan_enabled"), !isOn($("fan_enabled"))); showGpioFields(); });
  $("case").addEventListener("change", showGpioFields);
  document.querySelectorAll("#accent-swatches [data-name]").forEach(function (b) {
    b.addEventListener("click", function () { selectAccent(b.dataset.name); });
  });
  $("save-general").addEventListener("click", function () { saveGeneral(); });
  $("save-gpio").addEventListener("click", function () { saveGpio(); });
  $("save-updates").addEventListener("click", function () { saveUpdates(); });
  $("code-check").addEventListener("click", checkCode);
  $("code-update").addEventListener("click", updateCode);
  $("soloist-check").addEventListener("click", checkSoloist);
  $("soloist-update").addEventListener("click", updateSoloist);

  loadConfig().catch(function (err) { showError($("general-status"), err); });
  loadHardware().catch(function (err) { showError($("gpio-status"), err); });
  setInterval(refreshSpotifyStatus, 15000);
  setInterval(refreshAirplayStatus, 15000);
  loadCode();
  loadSoloist();
})();
