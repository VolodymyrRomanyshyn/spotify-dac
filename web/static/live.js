// What the box is doing now: one shared state for every screen, and the actions that change it.
// One request (/api/now) is asked every 2 seconds on the Playing screen, every 5 seconds on the others,
// and not at all while the page is hidden.
const live = (function () {
  const FAST_MS = 2000, SLOW_MS = 5000, STATUS_MS = 30000;
  const SOURCES = ["spotify", "radio", "airplay"];
  const state = {
    ready: false,       // the first answer has arrived
    online: true,       // the last request was answered
    features: { spotify: false, radio: false, airplay: false },
    spotify: null, radio: null, airplay: null,
    volume: null,
    stations: [],
    connecting: null,   // the station that was tapped and is being started (this takes a few seconds)
    source: null,       // what the Playing screen shows; the user changes it, and it is what plays when the screen opens
    lastActive: null,   // the source that played last while the app was open
    status: null,       // the last answer of /api/status
  };
  const listeners = [];
  let spotifyAt = 0;            // when the track position was read; it moves on by itself between answers
  let timer = null, fast = true, stopped = false;
  let busy = 0, changes = 0;    // an answer that was asked before a change must not undo what the page shows
  let volumeTimer = null, volumeHeld = false, skipTimer = null;
  let lastStation = store.get("lastStation");
  let statusAt = 0, wasPlaying = null;

  function changed() { listeners.forEach(function (listener) { listener(state); }); }

  // ---- asking ----
  function schedule(ms) {
    clearTimeout(timer);
    if (!stopped && !document.hidden) timer = setTimeout(refresh, ms === undefined ? (fast ? FAST_MS : SLOW_MS) : ms);
  }
  async function refresh() {
    clearTimeout(timer);
    const asked = changes;
    try {
      const now = await api("/api/now");
      state.online = true;
      if (busy || asked !== changes) { schedule(500); changed(); return; }
      state.features = now.features;
      state.spotify = now.spotify;
      state.radio = now.radio;
      state.airplay = now.airplay;
      spotifyAt = Date.now();
      if (!volumeHeld) state.volume = now.volume;
      const playing = playingSource();
      if (playing !== wasPlaying) statusAt = Math.min(statusAt, Date.now() - STATUS_MS + 3000);  // the sound card changes too
      wasPlaying = playing;
      state.lastActive = playing || state.lastActive;
      if (state.source === null || !state.features[state.source]) state.source = firstSource();
      if (follow) followPlayer();
      follow = false;
      state.ready = true;
    } catch (err) {
      if (err.status === 401) return;  // the sign-in screen is shown; the app starts again after it
      state.online = false;
    }
    changed();
    if (fast && state.ready && Date.now() - statusAt > STATUS_MS) refreshStatus();
    schedule();
  }
  // the status runs many commands on the Pi, so it is asked rarely
  async function refreshStatus() {
    statusAt = Date.now();
    state.status = await api("/api/status").catch(function () { return state.status; });
    changed();
    return state.status;
  }
  async function loadStations() {
    try { state.stations = (await api("/api/radio/stations")).stations || []; } catch (err) { /* radio is off, or no answer */ }
    changed();
    return state.stations;
  }
  async function saveStations(list) {
    state.stations = (await api("/api/radio/stations", { method: "PUT", body: list })).stations;
    changed();
  }

  // ---- what plays ----
  function playingSource() {
    if (state.connecting || (state.radio && state.radio.playing)) return "radio";
    if (state.spotify && state.spotify.status === "playing") return "spotify";
    if (state.airplay && state.airplay.active) return "airplay";
    return null;
  }
  function enabledSources() { return SOURCES.filter(function (name) { return state.features[name]; }); }
  // When the app opens: what plays, else the source used last, else the first one that is on.
  function firstSource() {
    const on = enabledSources(), last = store.get("source");
    return playingSource() || (on.includes(last) ? last : on[0] || null);
  }
  // Whoever comes to the player sees what plays, or played last (like the mini player), not the source they looked at. Used when the Playing screen opens
  // and when the app is shown again; the next answer decides, because what is known here can be old by then.
  let follow = false;
  function followPlayer() {
    const name = playingSource() || state.lastActive;
    if (name && state.features[name]) state.source = name;
  }
  function showWhatPlays() {
    follow = true;
    followPlayer();
    changed();
  }
  // only shows another source; what plays changes only with a control
  function setSource(name) {
    follow = false;
    state.source = name;
    store.set("source", name);
    changed();
  }

  // ---- what the player shows for a source: one form for the Playing screen and the mini player ----
  const FILE_NAME = /\.(m3u8?|mp3|aac|ogg|opus|pls)$/i;
  // a title that is only a file or mount name (playlist.m3u8, radiokrakow) is not a song
  function streamTitle(title, station) {
    if (!title || FILE_NAME.test(title)) return "Live";
    const mount = ((station.url || "").split("?")[0].split("/").filter(Boolean).pop() || "").replace(/;?\.mp3$/i, "");
    const same = title.toLowerCase();
    return same === mount.toLowerCase() || same === (station.name || "").toLowerCase() ? "Live" : title;
  }
  function describe(source) {
    if (source === "spotify") {
      const now = state.spotify;
      if (!now) return { source, title: "Spotify is not answering", sub: "It may still be starting.", off: true };
      const playing = now.status === "playing";
      return {
        source, playing, title: now.name || "Nothing playing",
        sub: now.name ? (now.artists || []).join(", ") || (playing ? "Spotify" : "Paused") : "Spotify",
        hint: now.name ? null : "Start a song in the Spotify app and choose this speaker.",
        cover: now.cover || null, action: now.name || now.status ? (playing ? "pause" : "play") : null,
      };
    }
    if (source === "radio") {
      const radio = state.radio || {};
      const id = state.connecting || radio.playing || lastStation;
      const station = state.stations.find(function (s) { return s.id === id; }) || null;
      const playing = !!(state.connecting || radio.playing);
      if (!station && !playing) return { source, title: "Internet radio", sub: state.stations.length ? "Choose a station." : "No stations yet. Add one on the Stations tab." };
      return {
        source, playing, station, title: station ? station.name : "Internet radio",
        sub: state.connecting ? "Connecting..." : radio.reconnecting ? "Reconnecting..." : playing ? streamTitle(radio.title, station || {}) : "Stopped",
        waiting: !!(state.connecting || radio.reconnecting), action: playing ? "stop" : "play",
      };
    }
    const air = state.airplay;
    if (!air) return { source: "airplay", title: "AirPlay", sub: "Not reachable", off: true };
    return {
      source: "airplay", playing: air.active, title: air.name || "AirPlay",
      sub: air.playing ? "Playing from an Apple device" : air.active ? "On" : "Off",
      hint: air.playing ? "" : (air.active ? "Choose" : "Turn it on, then choose") + " this speaker on your iPhone, iPad or Mac.",
      action: "power",
    };
  }
  function position() {
    const now = state.spotify;
    if (!now || !now.duration_ms) return null;
    const moved = now.status === "playing" ? Date.now() - spotifyAt : 0;
    return Math.min(now.duration_ms, (now.position_ms || 0) + moved);
  }

  // ---- actions ----
  // the page shows the new state at once; the box is asked again a moment after it has done the work
  async function act(work) {
    busy++;
    changed();
    try {
      await work();
    } catch (err) {
      toast(err.message, "bad");
    } finally {
      busy--;
      changes++;
      schedule(600);
    }
  }
  function spotifyControl(action, positionMs) {
    if (state.spotify && (action === "play" || action === "pause")) {
      state.spotify = Object.assign({}, state.spotify, { position_ms: position(), status: action === "play" ? "playing" : "paused" });
      spotifyAt = Date.now();
    }
    if (state.spotify && action === "seek") {
      state.spotify = Object.assign({}, state.spotify, { position_ms: positionMs });
      spotifyAt = Date.now();
    }
    return act(function () {
      return api("/api/spotify/control", { body: action === "seek" ? { action, position_ms: positionMs } : { action } });
    });
  }
  async function playStation(id) {
    clearTimeout(skipTimer);
    state.connecting = id;
    state.lastActive = "radio";
    changed();
    try {
      await api("/api/radio/play", { body: { id } });  // this also stops Spotify and AirPlay
      lastStation = id;
      store.set("lastStation", id);
      if (state.connecting === id) state.radio = { playing: id, title: null, reconnecting: false };
    } catch (err) {
      if (state.connecting === id) toast(err.message, "bad");
    } finally {
      if (state.connecting === id) state.connecting = null;  // another station may have been tapped meanwhile
      changes++;
      changed();
      schedule(300);
    }
  }
  // The next or the previous station of the list. Starting one takes seconds, so only the last of several quick taps is played.
  function skipStation(step) {
    const list = state.stations, id = state.connecting || (state.radio && state.radio.playing) || lastStation;
    if (!list.length) return;
    const at = list.findIndex(function (s) { return s.id === id; });
    const next = list[at < 0 ? 0 : (at + step + list.length) % list.length].id;
    state.connecting = next;
    changed();
    clearTimeout(skipTimer);
    skipTimer = setTimeout(function () { playStation(next); }, 600);
  }
  function stopRadio() {
    clearTimeout(skipTimer);
    state.connecting = null;
    if (state.radio) state.radio = { playing: null, title: null, reconnecting: false };
    return act(function () { return api("/api/radio/stop", { method: "POST" }); });
  }
  function setAirplay(on) {
    if (state.airplay) state.airplay = Object.assign({}, state.airplay, { active: on, playing: false });
    return act(function () { return api("/api/airplay", { body: { on } }); });
  }
  // the main button of a source
  function mainAction(source) {
    const view = describe(source);
    if (source === "spotify") return spotifyControl(view.action);
    if (source === "airplay") return setAirplay(!view.playing);
    return view.action === "stop" ? stopRadio() : playStation(view.station.id);
  }
  // One level for every source. It is sent when the finger rests; answers of the box do not move the slider meanwhile.
  function setVolume(percent) {
    volumeHeld = true;
    state.volume = Math.max(0, Math.min(100, Math.round(percent)));
    changed();
    clearTimeout(volumeTimer);
    volumeTimer = setTimeout(async function () {
      const sent = state.volume;
      try { await api("/api/volume", { body: { percent: sent } }); } catch (err) { toast(err.message, "bad"); }
      changes++;
      if (sent === state.volume) volumeHeld = false;
    }, 300);
  }

  document.addEventListener("visibilitychange", function () { if (!document.hidden && !stopped) { showWhatPlays(); refresh(); } });

  return {
    state, refresh, refreshStatus, loadStations, saveStations, playingSource, enabledSources, setSource, showWhatPlays, describe, position,
    spotifyControl, playStation, skipStation, stopRadio, mainAction, setVolume,
    onChange(listener) { listeners.push(listener); },
    setFast(on) { const was = fast; fast = on; if (on && !was) refresh(); },
    stop() { stopped = true; clearTimeout(timer); },
  };
})();
