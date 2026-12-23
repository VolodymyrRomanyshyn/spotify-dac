// The Playing screen: the source, what it plays, its controls, and the shared volume.
// The screen is built once; a poll only changes the parts that differ, so nothing flashes under a finger.
const playingScreen = (function () {
  const root = document.getElementById("view-playing");
  const NAMES = { spotify: "Spotify", radio: "Radio", airplay: "AirPlay" };

  // ---- the parts ----
  const backdrop = el("div", "backdrop");
  backdrop.setAttribute("aria-hidden", "true");
  const deviceName = el("p", "device-name");
  const warning = el("a", "warning");
  warning.href = "#/settings/status";
  warning.hidden = true;

  const switcher = el("div", "segments");
  switcher.setAttribute("role", "group");
  switcher.setAttribute("aria-label", "Source");
  const sourceButtons = {};
  Object.keys(NAMES).forEach(function (name) {
    const button = textButton("", function () { live.setSource(name); }, "segment");
    button.append(icon(name, 20), el("span", "", NAMES[name]), el("span", "live-dot"));
    sourceButtons[name] = button;
    switcher.append(button);
  });

  const art = el("div", "art");
  art.setAttribute("aria-hidden", "true");
  const artBox = el("div", "art-box");  // the space that is left; the cover is the largest square in it
  artBox.append(art);
  const title = el("h1", "track-title", "Loading...");
  const sub = el("p", "track-sub");
  const names = el("div", "track-names");
  names.append(title, sub);
  const queueButton = iconButton("queue", "Up next", showQueue);
  const track = el("div", "track");
  track.append(names, queueButton);

  const progress = el("input", "slider thin");
  progress.type = "range"; progress.min = 0; progress.max = 1000; progress.step = 1; progress.value = 0;
  progress.setAttribute("aria-label", "Track position");
  const elapsed = el("span", "", "-"), remaining = el("span", "", "-");
  const times = el("div", "times");
  times.append(elapsed, remaining);
  const progressBox = el("div", "progress");
  progressBox.append(progress, times);

  const controls = el("div", "controls");
  const previous = iconButton("prev", "Previous", function () { live.spotifyControl("prev"); }, "icon-btn", 34);
  const main = iconButton("play", "Play", function () { live.mainAction(live.state.source); }, "main-control", 38);
  const next = iconButton("next", "Next", function () { live.spotifyControl("next"); }, "icon-btn", 34);
  controls.append(previous, main, next);

  const volume = el("input", "slider");
  volume.type = "range"; volume.min = 0; volume.max = 100; volume.step = 1; volume.value = 0;
  volume.setAttribute("aria-label", "Volume");
  const volumeValue = el("span", "volume-value", "-");
  const volumeBox = el("div", "volume");
  volumeBox.append(
    iconButton("quiet", "Quieter", function () { live.setVolume(live.state.volume - 2); }), volume,
    iconButton("loud", "Louder", function () { live.setVolume(live.state.volume + 2); }), volumeValue);

  const strip = el("div", "strip");
  const stripBox = el("section", "strip-box");
  stripBox.setAttribute("aria-label", "Stations");
  stripBox.append(strip);
  const readout = el("a", "readout");
  readout.href = "#/settings/status";

  const panel = el("div", "player");
  const side = el("div", "player-side");
  side.append(track, progressBox, controls, volumeBox);
  panel.append(artBox, side);
  root.append(backdrop, deviceName, switcher, warning, panel, stripBox, readout);

  // ---- drawing ----
  function setSlider(input, value) {
    input.value = value;
    input.style.setProperty("--fill", (100 * (input.value - input.min) / (input.max - input.min)) + "%");
  }
  function formatTime(ms) {
    const total = Math.floor(ms / 1000), seconds = total % 60;
    return Math.floor(total / 60) + ":" + (seconds < 10 ? "0" : "") + seconds;
  }

  let artKey = null;
  function drawArt(view) {
    const image = view.cover || (view.station && view.station.logo) || null;
    const key = JSON.stringify([view.source, image, view.station && view.station.name]);
    if (key === artKey) return;
    artKey = key;
    art.className = "art" + (view.cover ? " cover" : image ? " logo" : "");
    function placeholder() {
      art.className = "art";
      art.replaceChildren(view.station ? el("span", "art-initials", initials(view.station.name)) : icon(view.source, 96));
      backdrop.style.backgroundImage = "";
    }
    if (!image) { placeholder(); return; }
    const picture = el("img");
    picture.alt = "";
    picture.addEventListener("error", function () { if (artKey === key) placeholder(); });
    picture.src = image;
    art.replaceChildren(picture);
    backdrop.style.backgroundImage = 'url("' + image.replace(/["\\\n]/g, encodeURIComponent) + '")';
  }

  let seeking = false;
  function drawProgress() {
    if (seeking || live.state.source !== "spotify") return;
    const now = live.state.spotify, at = live.position();
    progress.disabled = at === null;
    setSlider(progress, at === null ? 0 : Math.round(1000 * at / now.duration_ms));
    showTimes(at, now && now.duration_ms);
  }
  function showTimes(at, duration) {
    setText(elapsed, at === null ? "-" : formatTime(at));
    setText(remaining, at === null ? "-" : "-" + formatTime(Math.max(0, duration - at)));
  }

  let stripKey = null, stripShown = null;
  function drawStrip(state) {
    const radio = state.radio || {};
    const chosen = state.connecting || radio.playing;
    const key = JSON.stringify([state.stations, chosen, state.connecting, radio.reconnecting]);
    if (key === stripKey) return;
    stripKey = key;
    strip.replaceChildren(...state.stations.map(function (station) {
      const on = station.id === chosen;
      const button = el("button", "strip-item" + (on ? " on" : "") + (on && (state.connecting || radio.reconnecting) ? " waiting" : ""));
      button.type = "button";
      button.setAttribute("aria-pressed", String(on));
      button.append(stationThumb(station), el("span", "strip-name", station.name));
      button.addEventListener("click", function () { live.playStation(station.id); });
      return button;
    }));
    // a station that starts to play comes into view
    const active = strip.querySelector(".on");
    if (active && chosen !== stripShown && strip.clientWidth) {
      const hidden = active.offsetLeft < strip.scrollLeft || active.offsetLeft + active.offsetWidth > strip.scrollLeft + strip.clientWidth;
      if (hidden) strip.scrollLeft = active.offsetLeft - strip.clientWidth / 2 + active.offsetWidth / 2;
      stripShown = chosen;
    }
  }

  function drawReadout(state) {
    const status = state.status;
    if (!status) { setText(readout, ""); return; }
    const card = status.dac.cards.find(function (c) { return !/bcm2835|Headphones/i.test(c.driver + " " + c.name); });
    const running = status.dac.streams.find(function (s) { return s.state === "RUNNING"; });
    setText(readout, (card ? card.name : "No sound card") + " · " + (running ? (running.rate ? running.rate / 1000 + " kHz" : "playing") : "idle"));
    const issues = status.problems.map(function (name) { return name + " is not running"; }).concat(status.warnings);
    warning.hidden = status.overall === "ok";
    setText(warning, "Check the status: " + (issues.join(", ") || status.overall));
  }

  let mainKey = null;
  function draw(state) {
    setText(deviceName, (app.device && app.device.name) || store.get("deviceName") || "DAC");
    if (!state.ready) {
      if (!state.online) { setText(title, "No connection"); setText(sub, "Check that the Pi is on and in the same network."); }
      return;
    }
    const on = live.enabledSources();
    switcher.hidden = on.length < 2;
    Object.keys(sourceButtons).forEach(function (name) {
      const button = sourceButtons[name];
      button.hidden = !state.features[name];
      button.setAttribute("aria-pressed", String(name === state.source));
      const playing = live.playingSource() === name;
      button.classList.toggle("live", playing);
      button.setAttribute("aria-label", NAMES[name] + (playing ? ", playing" : ""));
    });
    const source = state.source;
    root.dataset.source = source || "";
    if (!source) {
      setText(title, "Nothing is turned on");
      setText(sub, "Turn on Spotify, radio or AirPlay in Settings.");
      return;
    }
    const view = live.describe(source);
    setText(title, view.title);
    setText(sub, view.sub);
    sub.classList.toggle("waiting", !!view.waiting);
    drawArt(view);

    queueButton.hidden = progressBox.hidden = source !== "spotify";
    previous.hidden = next.hidden = source !== "spotify";
    previous.disabled = next.disabled = !view.action;
    const labels = { play: "Play", pause: "Pause", stop: "Stop", power: view.playing ? "Turn AirPlay off" : "Turn AirPlay on" };
    const key = source + view.action + view.playing;
    if (key !== mainKey) {
      mainKey = key;
      main.replaceChildren(icon(view.action || "play", 38));
      main.disabled = !view.action;
      main.setAttribute("aria-label", labels[view.action] || "Play");
      main.title = labels[view.action] || "Play";
      main.classList.toggle("off", view.action === "power" && !view.playing);
    }
    drawProgress();
    stripBox.hidden = source !== "radio" || !state.stations.length;
    if (source === "radio") drawStrip(state);
    if (state.volume !== null) {
      setSlider(volume, state.volume);
      setText(volumeValue, state.volume + "%");
    }
    drawReadout(state);
  }

  // ---- sliders ----
  volume.addEventListener("input", function () { live.setVolume(Number(volume.value)); });
  progress.addEventListener("pointerdown", function () { seeking = true; });
  ["pointerup", "pointercancel"].forEach(function (name) {
    progress.addEventListener(name, function () { setTimeout(function () { seeking = false; }, 0); });  // after "change"
  });
  progress.addEventListener("input", function () {
    seeking = true;
    setSlider(progress, progress.value);
    const now = live.state.spotify;
    if (now && now.duration_ms) showTimes(now.duration_ms * progress.value / 1000, now.duration_ms);
  });
  progress.addEventListener("change", function () {
    seeking = false;
    const now = live.state.spotify;
    if (now && now.duration_ms) live.spotifyControl("seek", Math.round(now.duration_ms * progress.value / 1000));
  });

  // ---- up next: asked only when the list is opened ----
  function showQueue() {
    const list = el("div", "queue");
    list.append(el("p", "empty", "Loading..."));
    openSheet("Up next", list);
    api("/api/spotify/queue").then(function (data) {
      const rows = data.lines.map(function (line) {
        const text = line.replace(/^\s*\d+\.\s*/, "");
        const cut = text.lastIndexOf(" - ");  // "Title - 2004 Remaster - Artist"
        const row = el("div", "row");
        row.append(rowText(cut > 0 ? text.slice(0, cut) : text, cut > 0 ? text.slice(cut + 3) : null));
        return row;
      });
      const box = el("div", "group-rows");
      box.append(...rows);
      list.replaceChildren(rows.length ? box : el("p", "empty", "Nothing is waiting to play."));
    }).catch(function (err) { list.replaceChildren(el("p", "empty", err.message)); });
  }

  let ticker = null;
  return {
    draw,
    show() {
      draw(live.state);
      clearInterval(ticker);
      ticker = setInterval(drawProgress, 500);  // moves the bar between answers; asks nothing
    },
    hide() { clearInterval(ticker); },
  };
})();
