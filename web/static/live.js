// What the box is doing now: one shared state for every screen, and the actions that change it.
// The box tells every change over one open connection (/api/events). While the page is hidden there is none, so the box has nobody
// to tell. When there is no such connection (another version on the box, too many open pages, the box restarts), the page asks:
// every 5 seconds on the Playing screen and every 10 on the others.
const live = (function () {
  const FAST_MS = 5000, SLOW_MS = 10000, STATUS_MS = 300000, ANSWER_MS = 20000;
  const BACK_MS = 8000;         // a question to a box that restarts: one that got lost must not hold up the next for long
  const APP_MS = 30000, RESTART_MS = 180000;  // a restart of the app, and of the box, takes less than this
  const LOST_MS = 120000;       // after this long without a word a box that was being switched off is probably off
  const GONE_MS = 2000;         // a box that does not answer has no work with it
  const SILENCE_MS = 40000;     // the box says something every 15 seconds; after this the connection is dead
  const RETRY_MS = 60000;       // until the next try, when the box has refused the connection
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
    leaving: null,      // {what, at}: the box has said that it goes (dac/api/leaving.py), and is not back yet
  };
  const listeners = [];
  let spotifyAt = 0;            // when the track position was read; it moves on by itself between answers
  let timer = null, fast = true, stopped = false;
  let turn = 0;                 // counts the requests: only the newest one may change the page
  let busy = 0, changes = 0;    // an answer that was asked before a change must not undo what the page shows
  let volumeTimer = null, volumeHeld = false;
  let lastStation = store.get("lastStation");
  let statusAt = 0, wasPlaying = null;
  let leavingBy = null;         // the connection that said it
  let stream = null, told = false;  // the open connection, and whether it has said something
  let silence = null, retryAt = 0;
  let openedAt = 0, heardAt = -Infinity;
  let recent = [], byStream = false;  // see hear(): the clocks of box and page, and whether the position came over the connection
  const deviceListeners = [];

  function changed() { listeners.forEach(function (listener) { listener(state); }); }

  // ---- what the box says ----
  // late: how long a message was on its way
  function take(now, late) {
    state.online = true;
    if (stream === null || stream !== leavingBy) state.leaving = leavingBy = null;  // it is back
    state.features = now.features;
    state.spotify = now.spotify;
    state.radio = now.radio;
    state.airplay = now.airplay;
    spotifyAt = Date.now() - (late || 0);
    byStream = late !== undefined;
    if (!volumeHeld) state.volume = now.volume;
    const playing = playingSource();
    if (playing !== wasPlaying) statusAt = Math.min(statusAt, Date.now() - STATUS_MS + 3000);  // the sound card changes too
    wasPlaying = playing;
    state.lastActive = playing || state.lastActive;
    if (state.source === null || !state.features[state.source]) state.source = firstSource();
    if (follow) followPlayer();
    follow = false;
    state.ready = true;
    checkStations();
  }
  function listen() {
    if (stream || stopped || document.hidden || !window.EventSource) return;
    const mine = stream = new EventSource("/api/events");
    told = false;
    recent = [];
    openedAt = Date.now();
    // the browser would try again by itself, but not after a refusal, and it does not notice a box without power
    function lost() {
      if (stream !== mine) return;
      // it is tried again at once when it worked, soon when it did a moment ago (the box restarts), and else it is refused
      const now = Date.now();
      retryAt = told && now - openedAt > 5000 ? 0 : now + (now - heardAt < RETRY_MS ? GONE_MS : RETRY_MS);
      hangUp();
      if (!state.leaving) return refresh();
      retryAt = 0;
      turn++;  // an answer that is still on its way does not mean that it is back
      state.online = false;
      changed();
      schedule(GONE_MS);
    }
    function hear(name, use) {
      mine.addEventListener(name, function (event) {
        if (stream !== mine) return;
        told = true;
        heardAt = Date.now();
        clearTimeout(silence);
        silence = setTimeout(lost, SILENCE_MS);
        // The id is the time of the box. The message that came fastest shows how the clocks differ, and every other one how late it is.
        // Only the last minutes count: in days the clocks go apart.
        const apart = Date.now() - Number(event.lastEventId), before = Math.min(...recent);
        if (byStream && recent.length && apart < before) spotifyAt -= before - apart;  // the position came later than it seemed
        recent.push(apart);
        if (recent.length > 20) recent.shift();
        if (use) use(JSON.parse(event.data), apart - Math.min(...recent));
        if (use) changed();
      });
    }
    silence = setTimeout(lost, ANSWER_MS);
    mine.onerror = lost;
    hear("ping");
    hear("leaving", function (what) {
      state.leaving = what && { what, at: Date.now() };  // null: it stays after all
      leavingBy = what && mine;
    });
    hear("now", function (now, late) {
      // the user has just changed something: the page shows that already, and asks when it is done
      if (busy || timer !== null) return;
      turn++;  // an answer that is still on its way is older
      take(now, late);
    });
    hear("device", function (device) { deviceListeners.forEach(function (listener) { listener(device); }); });
    hear("status", function (status) { state.status = status; statusAt = Date.now(); });
    // parts of the status, which comes before them
    hear("card", function (dac) { if (state.status) state.status = Object.assign({}, state.status, { dac }); });
    hear("soloist", function (api) {
      if (state.status) state.status = Object.assign({}, state.status, { soloist: Object.assign({}, state.status.soloist, { api }) });
    });
  }
  function hangUp() {
    clearTimeout(silence);
    if (stream) stream.close();
    stream = null;
    told = false;
  }

  // ---- asking ----
  // without a time: the next regular question, which is not needed while there is a connection for the changes
  function schedule(ms, again) {
    clearTimeout(timer);
    timer = null;
    if (stopped || document.hidden || (stream && ms === undefined)) return;
    timer = setTimeout(function () { refresh(again); }, ms === undefined ? (fast ? FAST_MS : SLOW_MS) : ms);
  }
  async function refresh(again) {
    clearTimeout(timer);
    timer = null;
    const asked = changes, mine = ++turn, start = Date.now();
    try {
      const now = await api("/api/now", { timeout: state.leaving ? BACK_MS : ANSWER_MS });
      if (mine !== turn) return;
      state.online = true;
      if (busy || asked !== changes) { schedule(500); changed(); return; }
      take(now);
      if (Date.now() >= retryAt) listen();
    } catch (err) {
      if (err.status === 401) return;  // the sign-in screen is shown; the app starts again after it
      if (mine !== turn) return;
      state.online = false;
      retryAt = 0;  // it may be another version when it is back
      changed();
      return schedule(GONE_MS);
    }
    changed();
    // a slow answer has an old position of the song, and the box does not know that
    if (stream && again !== true && Date.now() - start > 1500) return schedule(100, true);
    if (!stream && (fast || !state.status) && Date.now() - statusAt > STATUS_MS) refreshStatus();
    schedule();
  }
  // the page opens, or is shown again
  function start() {
    retryAt = 0;
    listen();
    if (!stream) refresh();
  }
  // the status runs many commands on the Pi, so it is asked rarely
  async function refreshStatus() {
    statusAt = Date.now();
    state.status = await api("/api/status").catch(function () { return state.status; });
    changed();
    return state.status;
  }
  let stationsRead = false, stationsAsked = false, unknownStation = null;
  async function loadStations() {
    stationsAsked = true;
    try {
      state.stations = (await api("/api/radio/stations", { timeout: ANSWER_MS })).stations || [];
      stationsRead = true;
    } catch (err) { /* radio is off, or no answer: checkStations() asks again */ }
    stationsAsked = false;
    changed();
    return state.stations;
  }
  // Reads the list when it is still missing (radio was off when the app opened, or the Pi did not answer), and once
  // when a station plays that is not in it (added on another device).
  function checkStations() {
    if (!state.features.radio || stationsAsked) return;
    const id = state.radio && state.radio.playing;
    const unknown = !!id && id !== unknownStation && !state.stations.some(function (s) { return s.id === id; });
    if (stationsRead && !unknown) return;
    if (stationsRead) unknownStation = id;
    loadStations();
  }
  // change(list) returns the new list, or null when there is nothing to change. It gets the list that the box has now: the one of
  // this page can be old, and the box takes the whole list, so a change from another device would be undone.
  let saving = Promise.resolve();  // one change after the other
  function saveStations(change) {
    const mine = saving.then(async function () {
      const now = (await api("/api/radio/stations", { timeout: ANSWER_MS })).stations, list = change(now.slice());
      state.stations = list ? (await api("/api/radio/stations", { method: "PUT", body: list, timeout: ANSWER_MS })).stations : now;
      changed();
    });
    saving = mine.catch(function () { /* the caller shows it */ });
    return mine;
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
    follow = !told;  // what the box tells is never old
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
      if (!station && !playing) return { source, title: "Internet radio", sub: state.stations.length || !stationsRead ? "Choose a station." : "No stations yet. Add one on the Stations tab." };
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

  // What the user is told while the box is not there: null, or {title, text} for the whole screen, or {line, bad} above the page.
  function absence() {
    const { online, leaving } = state, since = leaving ? Date.now() - leaving.at : 0;
    if (leaving && leaving.what === "switching-off") {
      // the connection may be lost for a while, or the page was hidden: only the box knows when it is off
      return Date.now() - heardAt < LOST_MS ? { title: "Switching off", text: "Updates that are due are installed first. That can take a few minutes.", busy: true }
        : { title: "The box does not answer", text: "It was being switched off. It is off when its light is off. This page comes back when the box is on again." };
    }
    if (leaving && leaving.what === "off") {
      return { title: "Switched off", text: "Before you unplug it, wait until the light of the case is off (without a case: 10 seconds). This page comes back when the box is on again." };
    }
    if (leaving && leaving.what === "restart") {
      return since < RESTART_MS ? { title: "Restarting", text: "This takes about a minute. The page comes back by itself.", busy: true }
        : { title: "The box is not back yet", text: "Look whether it has power and a network. This page keeps trying." };
    }
    if (online) return null;
    return leaving && since < APP_MS ? { line: "The app is restarting..." } : { line: "Cannot reach the Pi. Trying again...", bad: true };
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
  function hereNow() { spotifyAt = Date.now(); byStream = false; }
  function spotifyControl(action, positionMs) {
    if (state.spotify && (action === "play" || action === "pause")) {
      state.spotify = Object.assign({}, state.spotify, { position_ms: position(), status: action === "play" ? "playing" : "paused" });
      hereNow();
    }
    if (state.spotify && action === "seek") {
      state.spotify = Object.assign({}, state.spotify, { position_ms: positionMs });
      hereNow();
    }
    return act(function () {
      return api("/api/spotify/control", { body: action === "seek" ? { action, position_ms: positionMs } : { action } });
    });
  }
  // a song of the queue; the box skips the songs before it, which takes a moment
  function playFromQueue(song) {
    const { uid, ...shown } = song;
    state.spotify = Object.assign({}, state.spotify, shown, { position_ms: 0, status: "playing" });
    hereNow();
    return act(function () { return api("/api/spotify/jump", { body: { uid } }); });
  }
  async function playStation(id) {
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
  function stopRadio() {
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
      if (sent !== state.volume) return;
      volumeHeld = false;
      schedule(600);
    }, 300);
  }

  // a page that nobody sees does not listen
  function hide() { hangUp(); clearTimeout(timer); timer = null; turn++; }
  function shownAgain() {
    showWhatPlays();
    start();
    if (stationsRead) loadStations();  // the box does not tell changes of this list
  }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) hide();
    else if (!stopped) shownAgain();
  });
  window.addEventListener("pagehide", hide);
  window.addEventListener("pageshow", function (event) { if (event.persisted && !stopped && !document.hidden) shownAgain(); });

  return {
    state, start, refresh, refreshStatus, loadStations, saveStations, playingSource, enabledSources, setSource, showWhatPlays, describe, position, absence,
    spotifyControl, playFromQueue, playStation, stopRadio, mainAction, setVolume,
    onChange(listener) { listeners.push(listener); },
    onDevice(listener) { deviceListeners.push(listener); },
    listening() { return !!stream; },
    setFast(on) { const was = fast; fast = on; if (on && !was && !stream) refresh(); },
    stop() { stopped = true; state.leaving = leavingBy = null; hide(); },  // the box answers: it wants a password
  };
})();
