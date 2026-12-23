// Settings > Updates: the web interface from GitHub, and Soloist (the Spotify player). Both show their state the same
// way. GitHub and Spotify are asked for a newer version only when the user presses "Check for updates".
const updatesScreen = (function () {
  // ---- one block: a headline, a bar while it runs, details, and the buttons ----
  function block(check, update) {
    const status = el("p", "update-state"), bar = el("progress", "update-progress"), detail = el("p", "update-detail");
    status.setAttribute("role", "status");
    bar.setAttribute("aria-label", "Update");
    bar.hidden = true;
    const extra = el("div"), buttons = el("div", "update-buttons");
    const checkButton = textButton("Check for updates", check), updateButton = textButton("Update", update, "btn main");
    updateButton.hidden = true;
    buttons.append(checkButton, updateButton);
    const box = el("div", "update-block");
    box.append(status, bar, detail, extra, buttons);
    return {
      box, extra, updateButton,
      // view: {text, tone, detail, busy, update}. "update" is the label of the update button, or null to hide it.
      draw(view) {
        setText(status, view.text);  // unchanged text is not read aloud again
        status.className = "update-state " + view.tone;
        setText(detail, view.detail);
        bar.hidden = !view.busy;
        checkButton.disabled = view.busy;
        updateButton.hidden = !view.update;
        if (view.update) setText(updateButton, view.update);
      },
    };
  }
  function when(seconds) {
    return new Date(seconds * 1000).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  // ---- Soloist: shown only when Spotify is on and Soloist is installed ----
  const SOLOIST_STAGES = { download: "Downloading the new version...", install: "Installing the new version...", restart: "Restarting Soloist..." };
  const soloist = block(checkSoloist, updateSoloist);
  const soloistGroup = group("Soloist (Spotify)", [soloist.box]);
  soloistGroup.hidden = true;
  let soloistTimer = null;
  let soloistStarted = false;  // an update was started or seen running here, and its result is awaited

  function version(number) { return number ? "Soloist " + number : "Soloist"; }
  function soloistView(info) {
    const last = info.last_update, newer = info.check === "newer";
    const installed = "Installed: " + (info.version || info.installed) + ".";
    if (info.updating) {
      return { text: SOLOIST_STAGES[info.stage] || "Starting the update...", tone: "", busy: true, update: null,
        detail: "Spotify stops for a few seconds when Soloist restarts. You can leave this screen; the update continues." };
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
    if (info.check === "up-to-date") return { text: "Soloist is up to date.", tone: "ok", busy: false, update: null, detail: installed + checked };
    return { text: "Not checked for updates yet.", tone: "", busy: false, update: null, detail: installed };
  }
  // one timer at a time: while an update runs, the Pi is asked every 2 seconds
  function followSoloist() {
    clearTimeout(soloistTimer);
    soloistTimer = setTimeout(loadSoloist, 2000);
  }
  function showSoloist(info) {
    soloistGroup.hidden = !info.available && !info.updating;
    if (info.updating) soloistStarted = true;
    soloist.draw(soloistView(info));
    if (info.updating) followSoloist(); else soloistStarted = false;
  }
  async function loadSoloist() {
    try {
      showSoloist(await api("/api/soloist"));
    } catch (err) {
      if (!soloistStarted) { soloistGroup.hidden = true; return; }  // hidden when Soloist cannot be asked
      soloist.draw({ text: "Waiting for the Pi to answer...", tone: "warn", busy: true, update: null,
        detail: "The update continues on the Pi. The result is shown when the Pi answers." });
      followSoloist();
    }
  }
  async function checkSoloist() {
    soloist.draw({ text: "Checking for a newer Soloist...", tone: "", busy: true, update: null, detail: "This can take a minute." });
    try {
      showSoloist(await api("/api/soloist/check", { body: {} }));
    } catch (err) {
      soloist.draw({ text: err.message, tone: "bad", busy: false, update: null, detail: "Nothing was changed." });
    }
  }
  async function updateSoloist() {
    const name = soloist.updateButton.textContent.replace(/^Update to /, "Update to Soloist ");
    if (!await confirmAction(name === "Try again" ? "Try the Soloist update again?" : name + "?",
      "Spotify stops playing for a few seconds while Soloist restarts. Your settings stay as they are.", "Update")) return;
    soloist.draw(soloistView({ updating: true }));
    try {
      await api("/api/soloist/update", { body: {} });
      soloistStarted = true;
      followSoloist();
    } catch (err) {
      soloist.draw({ text: err.message, tone: "bad", busy: false, update: "Try again", detail: "Nothing was changed." });
    }
  }

  // ---- the web interface from GitHub ----
  const CODE_STAGES = {
    download: "Downloading the update...", check: "Checking that the new version starts...",
    install: "Installing the new files...", restart: "Restarting the web interface...",
  };
  const CODE_LOST_SECONDS = 90;  // a restart takes a few seconds; after this long something is wrong
  const code = block(checkCode, updateCode);
  const changes = el("details", "changes"), changesTitle = el("summary"), changesList = el("ul");
  changes.append(changesTitle, changesList);
  changes.hidden = true;
  const installer = el("p", "update-detail"), command = el("code");
  installer.append("Some audio or system changes are not installed yet. To finish, run this on the Pi: ", command);
  installer.hidden = true;
  code.extra.append(changes, installer);
  let codeTimer = null, codeLostSince = null, codeRunning = false;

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
  function drawChanges(info) {
    const subjects = info.update_available ? info.commits || [] : [];
    const rows = subjects.map(function (subject) { return el("li", "", subject); });
    if (rows.length && info.count > rows.length) rows.push(el("li", "", "and " + (info.count - rows.length) + " more"));
    changesList.replaceChildren(...rows);
    changes.open = false;
    changes.hidden = !rows.length;
    changesTitle.textContent = "Show changes (" + (info.count || rows.length) + ")";
  }
  function showCodeProgress(info) {
    codeRunning = true;
    drawChanges({});
    installer.hidden = true;
    code.draw({ text: CODE_STAGES[info.stage] || "Starting the update...", tone: "", busy: true, update: null, detail: "The app reloads when the update is done." });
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
      if (info.updating) { showCodeProgress(info); followCode(); return; }
      if (info.last_update && info.last_update.state === "failed") {
        const last = info.last_update;
        codeRunning = false;
        code.draw({ text: "Update failed. " + (last.reason || ""), tone: "bad", busy: false, update: "Try again", detail: "Installed: " + last.from + "." });
        return;
      }
      location.reload();  // the new files; the app opens on the same screen, and Updates shows the result
    } catch (err) {
      if (err.status === 401) { location.reload(); return; }  // the restart ended the session
      codeLostSince = codeLostSince || Date.now();
      if (Date.now() - codeLostSince > CODE_LOST_SECONDS * 1000) {
        code.draw({ text: "The web interface has not come back.", tone: "bad", busy: true, update: null,
          detail: "Restart the Pi, or check that this device is on the same network. The app keeps trying." });
      } else showCodeProgress({ stage: "restart" });
      followCode();
    }
  }
  function showCode(info, justChecked) {
    if (info.updating) { showCodeProgress(info); followCode(); return; }
    code.draw(codeView(info, justChecked));
    drawChanges(info);
    command.textContent = "sudo bash " + info.source + "/install.sh";
    installer.hidden = !info.installer;
  }
  // when the screen opens: what the Pi knows already, without asking GitHub
  async function loadCode() {
    try { showCode(await api("/api/code/status"), false); } catch (err) {
      code.draw({ text: err.message, tone: "bad", busy: false, update: null, detail: "" });
    }
  }
  async function checkCode() {
    drawChanges({});
    code.draw({ text: "Checking GitHub...", tone: "", busy: true, update: null, detail: "" });
    try { showCode(await api("/api/code/update"), true); } catch (err) {
      code.draw({ text: err.message, tone: "bad", busy: false, update: null, detail: "" });
    }
  }
  async function updateCode() {
    if (!await confirmAction("Update the web interface?", "It restarts during the update, and the app reloads when it is done.", "Update")) return;
    showCodeProgress({});
    try {
      await api("/api/code/update", { body: { confirm: true } });
      followCode();
    } catch (err) {
      codeRunning = false;
      code.draw({ text: err.message, tone: "bad", busy: false, update: "Try again", detail: "Nothing was changed." });
    }
  }

  // ---- how often updates run by themselves ----
  const DAYS = [
    ["SOLOIST_UPDATE_AFTER_DAYS", "Soloist", "Update Soloist after (days)"],
    ["APT_UPGRADE_AFTER_DAYS", "System packages", "Update system packages after (days)"],
  ];
  const daysHost = el("div");
  function drawDays(config) {
    const rows = DAYS.filter(function (d) { return d[0] !== "SOLOIST_UPDATE_AFTER_DAYS" || config.values.SPOTIFY_ENABLED !== "no"; }).map(function (d) {
      const value = config.values[d[0]] || "";
      const text = value === "" ? "Not set" : value === "0" ? "Every time" : value === "1" ? "After 1 day" : "After " + value + " days";
      return settingsScreen.valueRow(d[1], text, function () {
        const input = field(d[2], { type: "text", inputmode: "numeric", value, maxlength: 3 }, config.editable[d[0]]);
        openForm({ title: d[1], fields: [input], async save() { await settingsScreen.saveConfig({ [d[0]]: input.input.value.trim() }); } });
      });
    });
    const trigger = { poweroff: "Updates run by themselves when the box is switched off, at most this often.",
      boot: "Updates run by themselves when the box starts, at most this often." }[config.values.UPDATE_TRIGGER];
    daysHost.replaceChildren(group("Automatic updates", rows, trigger || "Updates do not run by themselves on this box."));
  }

  let shown = false;
  return {
    title: "Updates",
    busy() { return codeRunning; },
    show(host) {
      host.replaceChildren(group("Web interface", [code.box]), soloistGroup, daysHost);
      shown = true;
      settingsScreen.loadConfig().then(drawDays).catch(function (err) { toast(err.message, "bad"); });
      if (!codeRunning) loadCode();
      if (!soloistStarted) loadSoloist();
    },
    drawConfig(config) { if (shown) drawDays(config); },
    hide() { shown = false; },
  };
})();
