// Status page: reads /api/status every 10 seconds and draws one card per group.
(function () {
  const REFRESH_MS = 10000;
  const root = document.documentElement;
  const cards = document.getElementById("cards");
  const banner = document.getElementById("banner");
  const overall = document.getElementById("overall");
  const overallText = document.getElementById("overall-text");
  const overallDetail = document.getElementById("overall-detail");
  const updated = document.getElementById("updated");

  // ---- helpers ----
  function row(label, value) {
    const r = el("div", "row");
    r.append(el("span", "", label), el("span", "", value === null || value === undefined || value === "" ? "-" : String(value)));
    return r;
  }
  // reasons: what is wrong, shown under the title when the card is not green
  function card(title, mark, body, reasons) {
    const c = el("section", "card");
    const h = el("h2");
    h.append(el("span", "mark " + mark), document.createTextNode(title));
    c.append(h);
    if (mark !== "ok" && reasons && reasons.length) c.append(el("p", "reason " + mark, reasons.join(" - ")));
    c.append(...body);
    return c;
  }
  function uptimeText(seconds) {
    if (seconds === null || seconds === undefined) return "-";
    const d = Math.floor(seconds / 86400), h = Math.floor((seconds % 86400) / 3600), m = Math.floor((seconds % 3600) / 60);
    return (d ? d + " d " : "") + h + " h " + m + " min";
  }
  function isOnboard(card) {
    return card.driver.indexOf("bcm2835") === 0 || card.name.indexOf("Headphones") === 0;
  }
  function dacCardNames(dac) {
    const dacs = dac.cards.filter(c => !isOnboard(c)).map(c => c.name);
    return dacs.length ? dacs.join(", ") : null;
  }
  function onboardText(dac) {
    return dac.cards.some(isOnboard) ? "present, not used" : "none";
  }
  function dacMark(dac) {
    return dacCardNames(dac) ? "ok" : "error";
  }
  function playingText(dac) {
    const running = dac.streams.filter(x => x.state === "RUNNING");
    if (!running.length) return "idle";
    const first = running[0];
    return "RUNNING on " + first.card + (first.rate ? ", " + first.rate + " Hz" : "");
  }
  function yesNo(value) {
    return value === null || value === undefined ? "-" : (value ? "yes" : "no");
  }
  function soloistMark(sol) {
    if (!sol.version || !sol.api.reachable) return "error";
    if (sol.api.logged_in === false) return "warning";
    return "ok";
  }
  const MARK_TEXT = { ok: "OK", warning: "Warning", error: "Problem" };

  // ---- drawing ----
  function draw(s) {
    overall.className = "overall " + (s.overall === "error" ? "error" : s.overall === "warning" ? "warning" : "ok");
    overallText.textContent = MARK_TEXT[s.overall] || s.overall;
    const issues = [].concat(s.problems.map(p => "service not running: " + p), s.warnings);
    overallDetail.textContent = issues.length ? issues.join(" - ") : "Everything is running.";

    const services = s.services.map(function (svc) {
      let mark = "ok";
      if (svc.enabled === "enabled" && svc.active !== "active") mark = "error";
      if (svc.enabled !== "enabled" && svc.active === "active") mark = "warning";
      const r = el("div", "row");
      r.append(el("span", "", svc.name), el("span", "tag " + mark, svc.enabled + " / " + svc.active));
      return r;
    });

    const soloist = s.soloist.version ? "" : null;
    const diskUsed = s.system.disk_used_percent || 0;
    const cpuUse = s.system.cpu_percent || 0;
    const cardsList = [
      card("Services", s.services.some(x => x.enabled === "enabled" && x.active !== "active") ? "error" : "ok", services,
        s.services.filter(x => x.enabled === "enabled" && x.active !== "active").map(x => x.name + " is enabled but not running")
          .concat(s.services.filter(x => x.enabled !== "enabled" && x.active === "active").map(x => x.name + " runs but is not enabled at boot"))),
      card("Soloist", soloistMark(s.soloist), [
        row("Version", s.soloist.version || "not found"),
        row("Local API (websocket)", s.soloist.api.websocket || "not listening"),
        row("API reachable", yesNo(s.soloist.api.reachable)),
        row("Logged in to Spotify", yesNo(s.soloist.api.logged_in)),
        row("Active device", yesNo(s.soloist.api.active_device)),
      ], [
        !s.soloist.version ? "Soloist is not installed" : null,
        s.soloist.version && !s.soloist.api.reachable ? "Soloist does not answer on its local API (the service may be stopped)" : null,
        s.soloist.api.logged_in === false ? "not logged in to Spotify: pair the device from the Spotify app" : null,
      ].filter(Boolean)),
      card("DAC", dacMark(s.dac), [
        row("Sound card", dacCardNames(s.dac) || "not found"),
        row("Onboard audio", onboardText(s.dac)),
        row("Playing", playingText(s.dac)),
      ], [dacCardNames(s.dac) ? null : "no sound card found: check the DAC cable and power"].filter(Boolean)),
      card("Power and heat", s.power.flags && (s.power.flags.undervoltage_now) ? "error"
        : (s.power.flags && (s.power.flags.throttled_seen || s.power.flags.undervoltage_seen) ? "warning" : "ok"), [
        row("Undervoltage now", s.power.flags ? (s.power.flags.undervoltage_now ? "yes" : "no") : "not available"),
        row("Throttled earlier", s.power.flags ? (s.power.flags.throttled_seen || s.power.flags.undervoltage_seen ? "yes" : "no") : "-"),
        row("CPU temperature", s.power.temperature_c === null ? "-" : s.power.temperature_c + " C"),
      ], [
        s.power.flags && s.power.flags.undervoltage_now ? "undervoltage now: use a 5 V power supply with enough current" : null,
        s.power.flags && !s.power.flags.undervoltage_now && (s.power.flags.throttled_seen || s.power.flags.undervoltage_seen)
          ? "the Pi was throttled or short of power earlier (check the power supply)" : null,
      ].filter(Boolean)),
      card("System", diskUsed > 90 || cpuUse > 90 ? "error" : diskUsed > 80 || cpuUse > 80 ? "warning" : "ok", [
        row("Uptime", uptimeText(s.system.uptime_seconds)),
        row("Disk used", s.system.disk_used_percent === null ? "-" : s.system.disk_used_percent + " %"),
        row("CPU use", s.system.cpu_percent === null ? "measuring" : s.system.cpu_percent + " %"),
        row("Load 1 / 5 / 15 min", (s.system.load || []).join(" / ") || "-"),
        row("Addresses", s.system.addresses.join(", ") || "-"),
      ].concat(Object.keys(s.system.network || {}).map(function (name) {
        const n = s.system.network[name];
        return row("Network " + name, "down " + n.rx_kbps + " KB/s, up " + n.tx_kbps + " KB/s");
      })), [
        diskUsed > 90 ? "disk " + diskUsed + " % full: free space now" : null,
        diskUsed > 80 && diskUsed <= 90 ? "disk " + diskUsed + " % full (warning above 80 %)" : null,
        cpuUse > 90 ? "CPU busy at " + cpuUse + " %" : null,
        cpuUse > 80 && cpuUse <= 90 ? "CPU at " + cpuUse + " % (warning above 80 %)" : null,
      ].filter(Boolean)),
      s.airplay.installed ? card("AirPlay", "ok", [
        row("Allowed in Settings", yesNo(s.airplay.enabled)),
        row("Receiver", s.airplay.active ? "on" : "off"),
        row("Playing from an Apple device", s.airplay.active ? yesNo(s.airplay.playing) : "-"),
      ]) : null,
      card("Last update log", "ok", [
        s.last_update.length ? el("pre", "", s.last_update.join("\n")) : el("p", "muted", "No update log yet."),
      ]),
    ];
    cards.replaceChildren(...cardsList.filter(Boolean));
    void soloist;
  }

  // ---- Soloist: installed build, check for a newer one, update it ----
  function soloistCard(info) {
    const newer = info.check === "newer";
    const mark = info.updating || newer ? "warning" : "ok";
    const status = info.updating ? "installing..."
      : newer ? "a newer build is available"
      : info.check === "up-to-date" ? "up to date"
      : "not checked yet";
    const rows = [row("Installed", info.installed), row("Update", status)];
    if (info.checked_at) rows.push(row("Last checked", new Date(info.checked_at * 1000).toLocaleString()));
    const check = document.createElement("button");
    check.type = "button";
    check.className = "ctl small";
    check.textContent = "Check for update";
    check.disabled = info.updating;
    check.addEventListener("click", function () { soloistAction("/api/soloist/check", check, null); });
    const update = document.createElement("button");
    update.type = "button";
    update.className = "ctl small main";
    update.textContent = "Update Soloist";
    update.disabled = info.updating || !newer;
    update.addEventListener("click", function () {
      soloistAction("/api/soloist/update", update, "Update Soloist now? Music stops for about a minute while it restarts.");
    });
    const bar = document.createElement("div");
    bar.className = "actions";
    bar.append(check, update);
    rows.push(bar);
    return card("Soloist", mark, rows);
  }
  async function soloistAction(path, button, question) {
    if (question && !window.confirm(question)) return;
    button.disabled = true;
    try {
      await api(path, { method: "POST" });
    } catch (err) {
      window.alert(err.message);
    }
    loadSoloist();
  }
  async function loadSoloist() {
    try {
      const info = await api("/api/soloist");
      cards.append(soloistCard(info));
      if (info.updating) setTimeout(loadSoloist, 5000);  // follow the update until it finishes
    } catch (err) {
      /* the other cards still show; the Soloist card appears on the next refresh */
    }
  }

  // ---- loading ----
  async function load() {
    try {
      const response = await fetch("/api/status", { cache: "no-store", credentials: "same-origin" });
      const body = await response.json();
      if (response.status === 401) {
        showBanner("Sign in is required. The login page is not built yet.");
        return;
      }
      if (!body.ok) throw new Error(body.error || "request failed");
      banner.hidden = true;
      draw(body.data);
      loadSoloist();
      updated.textContent = "Updated " + new Date().toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch (err) {
      showBanner("Cannot reach the Pi (" + err.message + "). Showing the last values.");
    }
  }
  function showBanner(text) {
    banner.textContent = text;
    banner.hidden = false;
  }

  document.getElementById("refresh").addEventListener("click", load);
  load();
  setInterval(load, REFRESH_MS);
})();
