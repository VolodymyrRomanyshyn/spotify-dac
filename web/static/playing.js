// The Playing screen: the source, what it plays, its controls, and the shared volume.
// The screen is built once; a poll only changes the parts that differ, so nothing flashes under a finger.
// Every source uses the same frame: the cover, two lines of text, a button beside them, a line with times or a hint,
// three controls, the volume, and a shelf: the stations, or the next song. A part that a source does not need
// keeps its place, so nothing moves between sources.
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
    const sign = el("span", "segment-icon");  // the dot of the source that plays sits on the icon: the label never moves
    sign.append(icon(name, 20), el("span", "live-dot"));
    button.append(sign, el("span", "", NAMES[name]));
    sourceButtons[name] = button;
    switcher.append(button);
  });

  const art = el("div", "art");
  art.setAttribute("aria-hidden", "true");
  const artBox = el("div", "art-box");  // the space that is left; the cover is the largest square in it
  artBox.append(art);
  const title = el("h1", "track-title"), sub = el("p", "track-sub");
  title.append(el("span", "", "Loading..."));
  sub.append(el("span"));
  const names = el("div", "track-names");
  names.append(title, sub);
  const listButton = iconButton("queue", "Up next", function () { if (live.state.source === "radio") showStations(); else showQueue(); });
  const track = el("div", "track");
  track.append(names, listButton);

  const progress = el("input", "slider thin");
  progress.type = "range"; progress.min = 0; progress.max = 1000; progress.step = 1; progress.value = 0;
  progress.setAttribute("aria-label", "Track position");
  const elapsed = el("span", "", "-"), remaining = el("span", "", "-");
  const times = el("div", "times");
  times.append(elapsed, remaining);
  const progressBox = el("div", "progress");
  progressBox.append(progress, times);
  const hint = el("p", "hint");
  const slot = el("div", "slot");
  slot.append(progressBox, hint);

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
    iconButton("quiet", "Quieter", function () { stepVolume(-2); }), volume,
    iconButton("loud", "Louder", function () { stepVolume(2); }), volumeValue);

  // the shelf has the same height for every source
  const strip = el("div", "strip");
  strip.setAttribute("role", "group");
  strip.setAttribute("aria-label", "My stations");
  // a mouse wheel turns up and down only; a trackpad and a finger move the row by themselves
  strip.addEventListener("wheel", function (event) {
    if (event.deltaX || strip.scrollWidth <= strip.clientWidth) return;
    strip.scrollLeft += event.deltaY;
    event.preventDefault();
  }, { passive: false });
  const upNext = textButton("", function () { showQueue(); }, "up-next");
  const upNextSong = el("span", "up-next-song");
  upNext.append(el("span", "up-next-label", "Up next"), upNextSong, icon("chevron", 20));
  const shelf = el("div", "shelf");
  shelf.append(strip, upNext);

  const readout = el("a", "readout");
  readout.href = "#/settings/status";

  const panel = el("div", "player");
  const side = el("div", "player-side");
  side.append(track, slot, controls, volumeBox);
  panel.append(artBox, side);
  root.append(backdrop, deviceName, switcher, warning, panel, shelf, readout);

  // ---- drawing ----
  function setSlider(input, value) {
    input.value = value;
    input.style.setProperty("--fill", (100 * (input.value - input.min) / (input.max - input.min)) + "%");
  }
  function setLabel(button, label) { if (button.title !== label) { button.title = label; button.setAttribute("aria-label", label); } }
  // one line; a text that is too long slides to its end and back
  function setLine(node, text) {
    if (node.firstChild.textContent === text) return;
    node.firstChild.textContent = text;
    fitLine(node);
  }
  function fitLine(node) {
    node.classList.remove("slide");
    const over = node.scrollWidth - node.clientWidth;
    if (over < 2) return;
    node.style.setProperty("--shift", -(over + 20) + "px");
    node.style.setProperty("--slide-time", 6 + over / 20 + "s");
    node.classList.add("slide");
  }
  new ResizeObserver(function () { fitLine(title); fitLine(sub); }).observe(names);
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
    art.className = "art";
    backdrop.classList.toggle("plain", !image);
    function placeholder() {
      art.className = "art plain";
      art.replaceChildren(view.station ? el("span", "art-initials", initials(view.station.name)) : icon(view.source, 96));
      backdrop.classList.add("plain");
      backdrop.style.backgroundImage = "";
    }
    if (!image) { placeholder(); return; }
    const picture = el("img");
    picture.alt = "";
    picture.addEventListener("error", function () { if (artKey === key) placeholder(); });
    // a logo that is not square is shown whole, on a blurred copy of itself, so the cover always has the same shape
    picture.addEventListener("load", function () {
      const ratio = picture.naturalWidth / picture.naturalHeight;
      if (artKey !== key || (ratio > 0.9 && ratio < 1.1)) return;
      const behind = picture.cloneNode();
      behind.className = "behind";
      picture.className = "whole";
      picture.before(behind);
    });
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

  // the line of the radio has no position: it is full while a station plays
  function drawRadioLine(view) {
    progress.disabled = true;
    setSlider(progress, view.playing && !view.waiting ? 1000 : 0);
    setText(elapsed, view.playing && !view.waiting ? "Live" : "");
    setText(remaining, (view.station && view.station.genre) || "");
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

  let stripKey = null, stripShown = null;
  function drawStrip(state) {
    const radio = state.radio || {}, chosen = state.connecting || radio.playing || null;
    const key = JSON.stringify([state.stations, chosen, state.connecting, radio.reconnecting]);
    if (key !== stripKey) {
      stripKey = key;
      strip.replaceChildren(...state.stations.map(function (station) {
        const on = station.id === chosen;
        const button = el("button", "strip-item" + (on ? " on" : "") + (on && (state.connecting || radio.reconnecting) ? " waiting" : ""));
        button.type = "button";
        button.setAttribute("aria-pressed", String(on));
        button.append(stationThumb(station), el("span", "strip-name", station.name));
        button.addEventListener("click", function () { if (!on) live.playStation(station.id); });
        return button;
      }));
    }
    // a station that starts to play comes into view
    if (chosen === stripShown || !strip.clientWidth) return;
    stripShown = chosen;
    const active = strip.querySelector(".on");
    if (!active) return;
    const hidden = active.offsetLeft < strip.scrollLeft || active.offsetLeft + active.offsetWidth > strip.scrollLeft + strip.clientWidth;
    if (hidden) strip.scrollLeft = active.offsetLeft - strip.clientWidth / 2 + active.offsetWidth / 2;
  }
  // asked once for every song, and only where the shelf is shown
  let nextFor = null;
  function drawUpNext(state) {
    const uri = state.spotify && state.spotify.uri;
    if (!uri) { nextFor = null; upNext.hidden = true; return; }
    if (uri === nextFor || !shelf.clientHeight) return;
    nextFor = uri;
    loadQueue().catch(function () { if (nextFor === uri) upNext.hidden = true; });
  }

  let mainKey = null;
  function draw(state) {
    setText(deviceName, (app.device && app.device.name) || store.get("deviceName") || "DAC");
    if (!state.ready) {
      if (!state.online) { setLine(title, "No connection"); setLine(sub, "Check that the Pi is on and in the same network."); }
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
      setLine(title, "Nothing is turned on");
      setLine(sub, "Turn on Spotify, radio or AirPlay in Settings.");
      return;
    }
    const view = live.describe(source);
    setLine(title, view.title);
    setLine(sub, view.sub);
    sub.classList.toggle("waiting", !!view.waiting);
    drawArt(view);

    const radio = source === "radio", spotify = source === "spotify", withLists = radio || spotify;
    progressBox.hidden = !!view.hint || !withLists || !!view.off;
    hint.hidden = !progressBox.hidden;
    setText(hint, view.hint || "");
    listButton.classList.toggle("empty-place", !withLists);
    [previous, next].forEach(function (button) { button.classList.toggle("empty-place", !spotify); });
    setLabel(listButton, radio ? "My stations" : "Up next");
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
    if (radio) drawRadioLine(view); else drawProgress();
    strip.hidden = !radio;
    if (radio) drawStrip(state);
    if (spotify) drawUpNext(state); else { upNext.hidden = true; nextFor = null; }
    if (state.volume !== null) {
      setSlider(volume, state.volume);
      setText(volumeValue, state.volume + "%");
    }
    drawReadout(state);
  }

  // ---- sliders ----
  // the level is not known before the first answer: a step from nothing would mute the box
  function stepVolume(by) { if (live.state.volume !== null) live.setVolume(live.state.volume + by); }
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

  // ---- the list beside the title: my stations, or what Spotify plays next ----
  function showStations() {
    const state = live.state, radio = state.radio || {}, chosen = state.connecting || radio.playing;
    const box = el("div", "group-rows");
    const dialog = openSheet("My stations", state.stations.length ? box : el("p", "empty", "No stations yet. Add one on the Stations tab."));
    state.stations.forEach(function (station) {
      const on = station.id === chosen, row = el("button", "row station-row");
      row.type = "button";
      row.append(stationThumb(station), rowText(station.name, station.genre || null));
      if (on) row.append(badge("Playing"));
      row.addEventListener("click", function () { dialog.close(); if (!on) live.playStation(station.id); });
      box.append(row);
      if (on) requestAnimationFrame(function () { row.scrollIntoView({ block: "center" }); });
    });
  }
  // resolves with the songs, and puts the first one on the shelf
  async function loadQueue() {
    const songs = (await api("/api/spotify/queue")).songs;
    setText(upNextSong, songs.length ? [songs[0].name, songs[0].artists.join(", ")].filter(Boolean).join(" · ") : "");
    upNext.hidden = !songs.length || live.state.source !== "spotify";
    return songs;
  }
  function showQueue() {
    const list = el("div", "queue");
    list.append(el("p", "empty", "Loading..."));
    const dialog = openSheet("Up next", list);
    loadQueue().then(function (songs) {
      const rows = songs.map(function (song) {
        const row = el("button", "row");
        row.type = "button";
        row.append(rowText(song.name || "Unknown song", song.artists.join(", ")));
        row.addEventListener("click", function () {
          dialog.close();
          upNext.hidden = true;  // the next song is known when the box has arrived at this one
          nextFor = song.uri;
          live.playFromQueue(song).then(function () { nextFor = null; });
        });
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
      live.showWhatPlays();
      draw(live.state);
      clearInterval(ticker);
      ticker = setInterval(drawProgress, 500);  // moves the bar between answers; asks nothing
    },
    hide() { clearInterval(ticker); },
  };
})();
