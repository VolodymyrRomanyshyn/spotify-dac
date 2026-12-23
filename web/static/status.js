// Settings > Status: everything about the box, asked every 10 seconds while it is open.
// A group that is fine shows one line and opens with a tap; a group with a problem is open and says what is wrong.
const statusScreen = (function () {
  const REFRESH_MS = 10000;
  let host = null, timer = null, shown = null, failed = null, loadedAt = null;
  const opened = {};  // what the user opened or closed, by group

  function text(value) { return value === null || value === undefined || value === "" ? "-" : String(value); }
  function line(label, value, tone) {
    const row = el("div", "fact");
    row.append(el("span", "", label), el("span", tone ? "tone-" + tone : "", text(value)));
    return row;
  }
  function yesNo(value) { return value === null || value === undefined ? "-" : value ? "yes" : "no"; }
  function uptime(seconds) {
    if (seconds === null || seconds === undefined) return "-";
    const d = Math.floor(seconds / 86400), h = Math.floor((seconds % 86400) / 3600), m = Math.floor((seconds % 3600) / 60);
    return (d ? d + " d " : "") + h + " h " + m + " min";
  }
  function isOnboard(card) { return card.driver.indexOf("bcm2835") === 0 || card.name.indexOf("Headphones") === 0; }

  // Each group: {id, title, mark, short, facts, reasons}
  function groups(s) {
    const list = [];
    const down = s.services.filter(function (x) { return x.enabled === "enabled" && x.active !== "active"; });
    const extra = s.services.filter(function (x) { return x.enabled !== "enabled" && x.active === "active"; });
    list.push({
      id: "services", title: "Services", mark: down.length ? "error" : "ok",
      short: s.services.filter(function (x) { return x.active === "active"; }).length + " running",
      facts: s.services.map(function (x) {
        return line(x.name, x.enabled + " / " + x.active, down.includes(x) ? "error" : extra.includes(x) ? "warning" : "ok");
      }),
      reasons: down.map(function (x) { return x.name + " is enabled but not running"; })
        .concat(extra.map(function (x) { return x.name + " runs but is not enabled at boot"; })),
    });

    const sol = s.soloist, solApi = sol.api;
    list.push({
      id: "soloist", title: "Soloist (Spotify)", mark: !sol.version || !solApi.reachable ? "error" : solApi.logged_in === false ? "warning" : "ok",
      short: solApi.reachable ? (solApi.logged_in === false ? "Not logged in" : "Online") : "Offline",
      facts: [
        line("Version", sol.version || "not found"), line("Local API", solApi.websocket || "not listening"),
        line("API reachable", yesNo(solApi.reachable)), line("Logged in to Spotify", yesNo(solApi.logged_in)),
        line("Active device", yesNo(solApi.active_device)),
      ],
      reasons: [
        !sol.version ? "Soloist is not installed" : !solApi.reachable ? "Soloist does not answer on its local API (the service may be stopped)" : null,
        solApi.logged_in === false ? "Not logged in to Spotify: pair the device from the Spotify app" : null,
      ],
    });

    const cards = s.dac.cards.filter(function (c) { return !isOnboard(c); }).map(function (c) { return c.name; });
    const running = s.dac.streams.find(function (x) { return x.state === "RUNNING"; });
    list.push({
      id: "dac", title: "Sound card", mark: cards.length ? "ok" : "error", short: cards.join(", ") || "Not found",
      facts: [
        line("Sound card", cards.join(", ") || "not found"), line("Onboard audio", s.dac.cards.some(isOnboard) ? "present, not used" : "none"),
        line("Playing", running ? "on " + running.card + (running.rate ? ", " + running.rate + " Hz" : "") : "idle"),
      ],
      reasons: [cards.length ? null : "No sound card found: check the DAC cable and power"],
    });

    const flags = s.power.flags, seen = flags && (flags.throttled_seen || flags.undervoltage_seen);
    list.push({
      id: "power", title: "Power and heat", mark: flags && flags.undervoltage_now ? "error" : seen ? "warning" : "ok",
      short: s.power.temperature_c === null ? "-" : s.power.temperature_c + " °C",
      facts: [
        line("Undervoltage now", flags ? yesNo(flags.undervoltage_now) : "not available"), line("Throttled earlier", flags ? yesNo(seen) : "-"),
        line("CPU temperature", s.power.temperature_c === null ? "-" : s.power.temperature_c + " °C"),
      ],
      reasons: [
        flags && flags.undervoltage_now ? "Undervoltage now: use a 5 V power supply with enough current"
          : seen ? "The Pi was throttled or short of power earlier (check the power supply)" : null,
      ],
    });

    const disk = s.system.disk_used_percent || 0, cpu = s.system.cpu_percent || 0;
    list.push({
      id: "system", title: "System", mark: disk > 90 || cpu > 90 ? "error" : disk > 80 || cpu > 80 ? "warning" : "ok",
      short: "Up " + uptime(s.system.uptime_seconds),
      facts: [
        line("Uptime", uptime(s.system.uptime_seconds)),
        line("Disk used", s.system.disk_used_percent === null ? "-" : s.system.disk_used_percent + " %"),
        line("CPU use", s.system.cpu_percent === null ? "measuring" : s.system.cpu_percent + " %"),
        line("Load 1 / 5 / 15 min", (s.system.load || []).join(" / ")), line("Addresses", s.system.addresses.join(", ")),
      ].concat(Object.keys(s.system.network || {}).map(function (name) {
        const n = s.system.network[name];
        return line("Network " + name, "down " + n.rx_kbps + " KB/s, up " + n.tx_kbps + " KB/s");
      })),
      reasons: [
        disk > 90 ? "Disk " + disk + " % full: free space now" : disk > 80 ? "Disk " + disk + " % full (warning above 80 %)" : null,
        cpu > 90 ? "CPU busy at " + cpu + " %" : cpu > 80 ? "CPU at " + cpu + " % (warning above 80 %)" : null,
      ],
    });

    if (s.airplay.installed) {
      list.push({
        id: "airplay", title: "AirPlay", mark: "ok", short: s.airplay.active ? "On" : "Off",
        facts: [
          line("Allowed in Settings", yesNo(s.airplay.enabled)), line("Receiver", s.airplay.active ? "on" : "off"),
          line("Playing from an Apple device", s.airplay.active ? yesNo(s.airplay.playing) : "-"),
        ],
      });
    }
    list.push({
      id: "log", title: "Last update log", mark: "ok", short: "",
      facts: [s.last_update.length ? el("pre", "", s.last_update.join("\n")) : el("p", "empty", "No update log yet.")],
    });
    return list;
  }

  function capital(text) { return text.charAt(0).toUpperCase() + text.slice(1); }
  function summary(status) {
    if (!status) return { tone: "", title: "Checking the Pi...", text: "" };
    const issues = status.problems.map(function (name) { return name + " is not running"; }).concat(status.warnings);
    if (status.overall === "ok") return { tone: "ok", title: "Everything is running", text: "" };
    return { tone: status.overall, title: status.overall === "error" ? "There is a problem" : "Warning", text: capital(issues.join(", ")) };
  }

  function draw() {
    if (!host) return;
    const status = live.state.status, top = summary(status);
    const hero = el("div", "status-hero " + top.tone);
    hero.append(icon(top.tone === "ok" ? "check" : "status", 28), rowText(top.title, [top.text, failed ? "Cannot reach the Pi (" + failed + "). These are the last values."
      : loadedAt ? "Updated " + loadedAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : ""].filter(Boolean).join(". ")));
    const parts = status ? groups(status).map(function (g) {
      const box = el("details", "group status-group");
      box.open = opened[g.id] === undefined ? g.mark !== "ok" : opened[g.id];
      const head = el("summary", "row");
      head.append(el("span", "mark " + g.mark), rowText(g.title), el("span", "row-value", g.short), icon("chevron", 18));
      head.addEventListener("click", function () { opened[g.id] = !box.open; });
      const reasons = (g.reasons || []).filter(Boolean);
      box.append(head, ...(g.mark !== "ok" ? reasons.map(function (r) { return el("p", "reason " + g.mark, r); }) : []), ...g.facts);
      return box;
    }) : [];
    // keep the keyboard focus on the same group when the values are drawn again
    const focused = Array.from(host.querySelectorAll("summary")).indexOf(document.activeElement);
    const grid = el("div", "status-grid");
    grid.append(...parts);
    host.replaceChildren(hero, grid);
    if (focused >= 0) { const again = host.querySelectorAll("summary")[focused]; if (again) again.focus({ preventScroll: true }); }
  }

  async function load() {
    clearTimeout(timer);
    try {
      live.state.status = await api("/api/status");
      loadedAt = new Date();
      failed = null;
    } catch (err) { failed = err.message; }
    if (!shown) return;
    draw();
    timer = setTimeout(function next() { if (document.hidden) timer = setTimeout(next, 1000); else load(); }, REFRESH_MS);
  }

  return {
    title: "Status", summary,
    action() { return iconButton("refresh", "Refresh", load, "icon-btn accent"); },
    show(box) { host = box; shown = true; draw(); load(); },
    hide() { shown = false; host = null; clearTimeout(timer); },
  };
})();
