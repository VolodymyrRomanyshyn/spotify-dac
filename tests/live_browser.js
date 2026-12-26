// The parts of a browser that live.js uses. See live_page.js.
const browser = (function () {
  let time = 1000000, count = 0;
  const timers = new Map(), handlers = {};
  const api = {
    asked: [], streams: [], saved: 0, slow: 0, drift: 0,
    box: {
      gone: false, refuses: false, locked: false,
      now: { features: { spotify: true, radio: false, airplay: false }, volume: 25, radio: null, airplay: null,
        spotify: { name: "A", artists: [], uri: "a", duration_ms: 200000, position_ms: 1000, status: "playing" } },
      stations: [],
      status: { overall: "ok", dac: { streams: [] }, soloist: { version: "1", api: { reachable: true } } },
    },
    pass(ms) {
      time += ms;
      Array.from(timers).forEach(function ([id, timer]) { if (timer.at <= time && timers.delete(id)) timer.run(); });
    },
    fire(name, event) { (handlers[name] || []).forEach(function (handler) { handler(event); }); },
    hide(on) { globalThis.document.hidden = on; api.fire("visibilitychange", {}); },
  };
  function listenTo(name, handler) { (handlers[name] = handlers[name] || []).push(handler); }
  Date.now = function () { return time; };
  globalThis.setTimeout = function (run, ms) { timers.set(++count, { at: time + (ms || 0), run }); return count; };
  globalThis.clearTimeout = function (id) { timers.delete(id); };
  globalThis.document = { hidden: false, addEventListener: listenTo };
  globalThis.window = globalThis;
  globalThis.addEventListener = listenTo;
  globalThis.store = { get() { return null; }, set() {} };
  globalThis.toast = function () {};
  globalThis.api = async function (path, options) {
    api.asked.push(path);
    await null;
    if (path === "/api/radio/stations" && !api.box.gone) {
      if (options && options.method === "PUT") { api.saved++; api.box.stations = JSON.parse(JSON.stringify(options.body)); }
      return { stations: JSON.parse(JSON.stringify(api.box.stations)) };
    }
    const answer = JSON.parse(JSON.stringify(path === "/api/now" ? api.box.now : path === "/api/status" ? api.box.status : {}));
    if (api.slow) { const ms = api.slow; api.slow = 0; await new Promise(function (done) { setTimeout(done, ms); }); }
    if (api.box.gone) throw new Error("The Pi does not answer");
    if (api.box.locked) throw Object.assign(new Error("sign in first"), { status: 401 });
    return answer;
  };
  globalThis.EventSource = class {
    constructor(path) {
      this.path = path; this.closed = false; this.heard = {};
      api.streams.push(this);
      const mine = this;
      if (api.box.refuses || api.box.gone || api.box.locked) Promise.resolve().then(function () { if (!mine.closed) mine.onerror(); });
    }
    addEventListener(name, handler) { this.heard[name] = handler; }
    // late: how long it was on its way
    say(name, data, late) { if (!this.closed && this.heard[name]) this.heard[name]({ data: JSON.stringify(data), lastEventId: String(Math.round(time * (1 - api.drift) + 5000000 - (late || 0))) }); }
    close() { this.closed = true; }
  };
  return api;
})();
