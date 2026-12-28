// Settings > Updates: the software of the box (Spotify DAC) from GitHub, and Soloist (the Spotify player). Both show their state the same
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
    soloist.draw({ text: "Checking for a newer Soloist...", tone: "", busy: true, update: null, detail: "When there is one, it is downloaded to see its version. That can take a minute." });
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

  // ---- Spotify DAC: everything on the box that is ours, from GitHub ----
  // The box says what a version is called: "1.2.0", or "1.2.0 (test version a1b2c3d)" when others have this number too, or only its commit.
  // the steps of dac/setup/steps.py, in their order; "back" comes only when a version is left again
  const CODE_STAGES = {
    download: "Downloading the update...", system: "Checking the box...", backup: "Saving a backup...",
    packages: "Installing packages...", user: "Checking the sound session...", settings: "Checking the settings...",
    version: "Checking that the new version starts...", files: "Preparing the services...", boot: "Checking the boot settings...",
    soloist: "Checking Soloist...", switch: "Switching to the new version...", check: "Checking that everything works...",
    back: "Going back to the version before...",
  };
  const MANY_NOTES = 8;  // more than these are folded: the buttons are below them
  const CODE_LOST_SECONDS = 90;  // a restart takes a few seconds; after this long something is wrong
  const code = block(checkCode, updateCode);
  const backButton = textButton("Go back", goBack);
  backButton.hidden = true;
  code.updateButton.after(backButton);
  let previous = null, goBackText = "";
  const changes = el("details", "changes"), changesTitle = el("summary"), changesList = el("div");
  changes.append(changesTitle, changesList);
  changes.hidden = true;
  const restart = el("p", "update-detail", "A boot setting was changed. Restart the box to finish.");
  restart.hidden = true;
  code.extra.append(changes, restart);
  let codeTimer = null, codeLostSince = null, codeRunning = false;

  // justChecked: GitHub has answered now; otherwise this is what the Pi knows from the last check
  function codeView(info, justChecked) {
    const last = info.last_update;
    if (info.error) return { text: info.error, tone: "bad", busy: false, update: null, detail: "" };
    const now = "Installed: " + info.name + "." + (["main", "stable"].includes(info.branch) ? "" : " Updates come from the branch " + info.branch + ".");
    const failed = last && last.state === "failed";
    // like every result, a failure is the headline until the next check: that one can have found a repaired version
    if (failed && isResult(info, justChecked)) {
      return { text: "It did not work. " + (last.reason || ""), tone: last.works ? "warn" : "bad", busy: false, update: info.update_available ? "Try again" : null,
        detail: now + " Tried " + when(last.at) + "." };
    }
    const done = !failed && isResult(info, justChecked);
    const finished = done ? (last.from_name ? "Previous version: " + last.from_name + ". " : "") + "Finished " + when(last.at) + "." : "";
    if (done && wentBack(info)) {
      return { text: "Went back to " + last.to_name + ".", tone: "ok", busy: false, detail: finished,
        update: info.update_available ? "Update to " + short(info.latest_name) : null };
    }
    if (info.update_available) {
      return { text: "Spotify DAC " + info.latest_name + " is available.", tone: "warn", busy: false, update: "Update to " + short(info.latest_name),
        detail: now + (failed && last.to === info.latest ? " This version could not be installed before: " + (last.reason || "") : "") +
          " The app restarts during the update." };
    }
    if (done) return { text: "Updated to " + last.to_name + ".", tone: "ok", busy: false, update: null, detail: finished };
    if (justChecked || info.checked_at) {
      return { text: "Spotify DAC is up to date.", tone: "ok", busy: false, update: null,
        detail: now + (info.checked_at ? " Checked " + when(info.checked_at) + "." : "") };
    }
    return { text: "Not checked for updates yet.", tone: "", busy: false, update: null, detail: now };
  }
  // the last run is the headline until the next check. One that stayed with the same version has only changed settings.
  function isResult(info, justChecked) {
    const last = info.last_update;
    return Boolean(last) && !justChecked && last.at >= (info.checked_at || 0) && (last.state === "failed" || last.from !== last.to);
  }
  function wentBack(info) { return info.last_update.to === info.current && info.previous_is_newer; }
  function short(name) { return name.replace("test version ", ""); }  // for a button
  function list(texts) {
    const box = el("ul");
    box.append(...texts.map(function (text) { return el("li", "", text); }));
    return box;
  }
  // What is new in the version that can be installed, or in the one that was just installed. A version that has no notes of its own,
  // like most test versions, shows the titles of its changes.
  function drawChanges(info, justChecked) {
    const result = isResult(info, justChecked) && !wentBack(info);
    const parts = (info.update_available ? info.notes : result ? info.last_update.notes : null) || [];
    const subjects = info.update_available && !parts.length ? info.commits : [];
    const count = parts.reduce(function (sum, part) { return sum + part.notes.length; }, 0);
    if (subjects.length) {
      changesList.replaceChildren(list(info.count > subjects.length ? subjects.concat("and " + (info.count - subjects.length) + " more") : subjects));
    } else {
      changesList.replaceChildren(...parts.flatMap(function (part) {
        return [parts.length > 1 || !part.number ? el("p", "changes-version", part.number || "Not released yet") : null, list(part.notes)].filter(Boolean);
      }));
    }
    changes.hidden = !count && !subjects.length;
    changes.open = count > 0 && count <= MANY_NOTES;
    const only = parts.length === 1 && parts[0].number ? " in " + parts[0].number : "";
    changesTitle.textContent = count ? "What is new" + only + (changes.open ? "" : " (" + count + ")") : "Show changes (" + info.count + ")";
  }
  function showCodeProgress(info) {
    codeRunning = true;
    drawChanges({});
    restart.hidden = backButton.hidden = true;
    const names = Object.keys(CODE_STAGES), step = names.indexOf(info.stage) + 1;
    code.draw({ text: CODE_STAGES[info.stage] || "Starting...", tone: "", busy: true, update: null,
      detail: (step && info.stage !== "back" ? "Step " + step + " of " + (names.length - 1) + ". " : "") + "The app reloads at the end." });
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
        if (info.error) code.draw({ text: "It did not work. " + (last.reason || ""), tone: "bad", busy: false, update: null, detail: "" });
        else showCode(info, false);
        return;
      }
      location.reload();  // the new files; the app opens on the same screen, and Updates shows the result
    } catch (err) {
      if (err.status === 401) { location.reload(); return; }  // the restart ended the session
      codeLostSince = codeLostSince || Date.now();
      if (Date.now() - codeLostSince > CODE_LOST_SECONDS * 1000) {
        code.draw({ text: "The web interface has not come back.", tone: "bad", busy: true, update: null,
          detail: "Restart the Pi, or check that this device is on the same network. The app keeps trying." });
      } else showCodeProgress({ stage: "switch" });
      followCode();
    }
  }
  // hidden when the version before is the newer one (after going back): then "Update to" leads there
  function drawBack(info) {
    previous = info.previous;
    backButton.hidden = !previous || info.update_available && previous.version === info.latest;
    // after going back, the other version is the newer one
    if (previous) setText(backButton, goBackText = (info.previous_is_newer ? "Return to " : "Go back to ") + short(previous.name));
  }
  function showCode(info, justChecked) {
    if (info.updating) { showCodeProgress(info); followCode(); return; }
    code.draw(codeView(info, justChecked));
    drawChanges(info, justChecked);
    drawBack(info);
    restart.hidden = !info.installer;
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
    const name = code.updateButton.textContent.replace(/^Update to /, "Update to Spotify DAC ");
    if (!await confirmAction(name === "Try again" ? "Try the update again?" : name + "?", "This takes a few minutes. Internet radio pauses for a moment. If the new version does not work, the box goes back by itself.", "Update")) return;
    startCode("/api/code/update", {}, "Try again");
  }
  async function goBack() {
    if (!previous || !await confirmAction(goBackText + "?", (/^\d+\.\d+\.\d+$/.test(previous.name) ? "" : "\u201c" + previous.subject + "\u201d. ") + "Your settings and stations stay.", goBackText.split(" to ")[0])) return;
    startCode("/api/code/rollback", { stage: "back" }, null);
  }
  async function startCode(path, progress, again) {
    showCodeProgress(progress);
    try {
      await api(path, { body: { confirm: true } });
      followCode();
    } catch (err) {
      codeRunning = false;
      code.draw({ text: err.message, tone: "bad", busy: false, update: again, detail: "Nothing was changed." });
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
      host.replaceChildren(group("Spotify DAC", [code.box]), soloistGroup, daysHost);
      shown = true;
      settingsScreen.loadConfig().then(drawDays).catch(function (err) { toast(err.message, "bad"); });
      if (!codeRunning) loadCode();
      if (!soloistStarted) loadSoloist();
    },
    drawConfig(config) { if (shown) drawDays(config); },
    hide() { shown = false; },
  };
})();
