// The real web/static/live.js with a small browser around it: a clock that the test moves, a box, and its open connections.
// Run by test_live_page.py, which puts live.js before this file. Prints one line for each check that fails, and "done" at the end.
(async function () {
  let failed = 0;
  function is(what, got, wanted) {
    if (JSON.stringify(got) !== JSON.stringify(wanted)) { failed++; print("FAIL " + what + ": " + JSON.stringify(got) + ", not " + JSON.stringify(wanted)); }
  }
  const box = browser.box;
  const streams = browser.streams;
  const open = function () { return streams.filter(function (s) { return !s.closed; }); };
  const asked = function (path) { return browser.asked.filter(function (p) { return p === path; }).length; };
  async function settle() { for (let i = 0; i < 50; i++) await null; }
  async function pass(ms) {  // in small steps, so that answers arrive in between
    for (let left = ms; left > 0; left -= 100) { browser.pass(Math.min(100, left)); await settle(); }
  }
  async function say(name, data, late) { open().forEach(function (s) { s.say(name, data, late); }); await settle(); }
  const now = function (change) { return Object.assign(JSON.parse(JSON.stringify(box.now)), change); };
  const nothing = function () { browser.asked.length = 0; };

  // the page opens
  live.start();
  await settle();
  is("one connection", open().length, 1);
  await say("now", box.now);
  await say("status", box.status);
  is("the state is there", [live.state.ready, live.state.volume, live.state.status.overall], [true, 25, "ok"]);

  // nothing changes for an hour
  nothing();
  for (let i = 0; i < 240; i++) { await pass(15000); await say("ping", null); }
  is("nothing is asked", browser.asked, []);
  is("still one connection", [streams.length, open().length], [1, 1]);

  // a change on the box
  await say("now", now({ volume: 40 }));
  is("the level", live.state.volume, 40);
  await say("card", { cards: [], streams: ["new"] });
  await say("soloist", { reachable: false });
  is("the sound card, and the rest of the status stays", [live.state.status.dac.streams, live.state.status.soloist, live.state.status.overall],
    [["new"], { version: "1", api: { reachable: false } }, "ok"]);
  let told = null;
  live.onDevice(function (device) { told = device.name; });
  await say("device", { name: "Box" });
  is("the device", told, "Box");

  // a message that comes late: the position is right all the same
  const song = function (at) { const n = now({}); n.spotify.position_ms = at; return n; };
  await say("now", song(0), 8000);
  is("8 seconds late", live.position(), 8000);
  await pass(10000);
  is("and it goes on", live.position(), 18000);

  // an answer to a question that comes late: it is asked once more
  nothing();
  browser.slow = 6000;
  live.refresh();
  await pass(7000);
  is("a slow answer is asked again", browser.asked, ["/api/now", "/api/now"]);
  is("and is right", Math.abs(live.position() - 1000) < 1500, true);  // the box of this test stands still at 1000

  // a page that stays open for a week, with a clock that is a bit faster than the one of the box
  browser.drift = 20e-6;
  for (let i = 0; i < 7 * 24 * 60 * 4; i++) { browser.pass(15000); open()[0].say("ping", null); }
  await say("now", song(0));
  is("after a week", live.position() < 100, true);
  browser.drift = 0;
  browser.hide(true);
  browser.hide(false);
  await say("now", now({ volume: 40 }));

  // the user pauses: a message from before does not undo it, and the page asks once when it is done
  nothing();
  live.spotifyControl("pause");
  await settle();
  await say("now", now({}));
  is("the page shows the pause", live.state.spotify.status, "paused");
  box.now.spotify.status = "paused";
  await pass(1000);
  is("one question after a change", browser.asked, ["/api/spotify/control", "/api/now"]);
  await say("now", now({ volume: 41 }));
  is("and it listens again", live.state.volume, 41);

  // an answer that is on its way when a newer message comes
  live.refresh();
  open().forEach(function (s) { s.say("now", now({ volume: 55 })); });
  await settle();
  is("the message counts", live.state.volume, 55);

  // the slider: messages do not move it, and a level that the box refuses is corrected
  live.setVolume(80);
  await say("now", now({ volume: 55 }));
  is("the slider stays", live.state.volume, 80);
  box.now.volume = 55;
  await pass(1500);
  is("what the box has", live.state.volume, 55);

  // hidden: no connection and no question; shown again: one connection
  nothing();
  browser.hide(true);
  is("hidden", open().length, 0);
  await pass(600000);
  is("hidden and silent", browser.asked, []);
  browser.hide(false);
  await settle();
  is("shown", open().length, 1);
  await say("now", now({ volume: 12 }));
  is("shown again: the state", live.state.volume, 12);
  browser.fire("pagehide", {});
  is("left", open().length, 0);
  browser.fire("pageshow", { persisted: true });
  is("back again", open().length, 1);
  await say("now", now({}));

  // the web server restarts
  box.gone = true;
  open()[0].onerror();
  await settle();
  is("the page says so", live.state.online, false);
  await pass(5000);
  is("no connection to a box that is gone", open().length, 0);
  box.gone = false;
  box.now.volume = 33;
  await pass(2500);
  is("it is back by itself", [live.state.online, live.state.volume, open().length], [true, 33, 1]);
  await say("now", now({}));

  // it stops: for a moment it still answers questions, but takes no new connection
  await pass(10000);
  box.refuses = true;
  open()[0].onerror();
  await pass(300);
  box.gone = true;
  await pass(6000);
  box.gone = box.refuses = false;
  await pass(3000);
  is("it listens again soon after a restart", [live.state.online, open().length], [true, 1]);
  box.now.spotify.status = "playing";
  await say("now", now({}), 6000);  // the first message is late
  const first = live.position();
  await say("ping", null);
  is("the next one shows it", live.position() - first, 6000);
  await pass(10000);
  box.refuses = true;
  open()[0].onerror();
  await pass(4000);
  box.refuses = false;
  await pass(6000);
  is("also when it was never seen gone", open().length, 1);
  await say("now", now({}));

  // the box loses its power: nothing ends the connection
  box.gone = true;
  await pass(41000);
  is("silence is noticed", live.state.online, false);
  box.gone = false;
  await pass(2500);
  is("and it is back", [live.state.online, open().length], [true, 1]);
  await say("now", now({}));

  // the box restarts, and says so
  await say("leaving", "restart");
  is("a restart is told", live.absence().title, "Restarting");
  browser.slow = 500;
  live.refresh();  // an answer that is still on its way when the connection ends
  open()[0].onerror();
  nothing();
  await pass(1500);
  is("the page waits a moment", [browser.asked, live.absence().title], [[], "Restarting"]);
  box.gone = true;
  await pass(60000);
  is("still away", [live.state.online, live.absence().title], [false, "Restarting"]);
  await pass(150000);
  is("too long", live.absence().title, "The box is not back yet");
  box.gone = false;
  await pass(3000);
  is("back", [live.absence(), live.state.leaving, open().length], [null, null, 1]);
  await say("now", now({}));

  // the switch of the case: the box is still there for a while
  await say("leaving", "switching-off");
  await say("now", now({ volume: 20 }));
  live.refresh();
  await settle();
  is("it is being switched off", [live.state.online, live.absence().title], [true, "Switching off"]);
  browser.hide(true);
  browser.hide(false);
  await say("leaving", "switching-off");
  await say("now", now({}));
  is("also for a page that comes back", live.absence().title, "Switching off");
  await say("leaving", null);
  is("it stays after all", [live.absence(), live.state.leaving], [null, null]);
  await say("leaving", "switching-off");
  box.gone = true;
  open()[0].onerror();
  await pass(60000);
  is("a connection that is lost is not the end", live.absence().title, "Switching off");
  await pass(90000);
  is("but not for ever", live.absence().title, "The box does not answer");
  browser.hide(true);
  await pass(600000);
  browser.hide(false);
  await pass(1000);
  is("also when the page was hidden", live.absence().title, "The box does not answer");
  box.gone = false;
  await pass(3000);
  await say("leaving", "switching-off");
  await say("now", now({}));
  await say("leaving", "off");
  box.gone = true;
  open()[0].onerror();
  is("off", live.absence().title, "Switched off");
  await pass(3600000);
  is("an hour later", live.absence().title, "Switched off");
  box.gone = false;
  await pass(3000);
  await say("now", now({}));
  is("on again", [live.absence(), open().length], [null, 1]);

  // only the app restarts
  await say("leaving", "app");
  is("nothing to see yet", live.absence(), null);
  box.gone = true;
  open()[0].onerror();
  is("one calm line", live.absence(), { line: "The app is restarting..." });
  await pass(31000);
  is("too long for that", live.absence(), { line: "Cannot reach the Pi. Trying again...", bad: true });
  box.gone = false;
  await pass(3000);
  await say("now", now({}));
  is("and back", live.absence(), null);

  // another version on the box, which does not know the connection
  box.refuses = true;
  open()[0].onerror();
  await pass(70000);
  is("refused", open().length, 0);
  nothing();
  const before = streams.length;
  await pass(300000);
  is("the page asks slowly", asked("/api/now") >= 55 && asked("/api/now") <= 66, true);  // every 5 s, and after each new try
  is("the status rarely", asked("/api/status") <= 2, true);
  is("and tries again once in a minute", streams.length - before >= 3 && streams.length - before <= 5, true);
  live.setFast(false);
  nothing();
  await pass(100000);
  is("more slowly on the other screens", asked("/api/now") >= 8 && asked("/api/now") <= 11, true);
  box.refuses = false;
  for (let i = 0; i < 75 && !open().length; i++) await pass(1000);
  is("until the box knows it", open().length, 1);
  await say("now", now({}));

  // My stations: another device changes them while this page has an old list
  const names = function () { return box.stations.map(function (s) { return s.id; }).join(); };
  const add = function (id) { return live.saveStations(function (list) { return list.concat([{ id }]); }); };
  box.stations = [{ id: "a" }, { id: "b" }];
  await live.loadStations();
  box.stations.push({ id: "c" });
  await add("d");
  is("the change of the other device stays", [names(), live.state.stations.length], ["a,b,c,d", 4]);
  await Promise.all([add("e"), add("f")]);
  is("two changes at once", names(), "a,b,c,d,e,f");
  browser.saved = 0;
  await live.saveStations(function () { return null; });
  is("nothing to change", browser.saved, 0);
  const last = box.stations.pop();
  await live.saveStations(function () { return null; });
  is("then the page still shows what the box has", live.state.stations.length, 5);
  box.stations.push(last);
  box.gone = true;
  let refused = null;
  await add("g").catch(function (err) { refused = err.message; });
  box.gone = false;
  is("a list that cannot be read is not replaced", [refused, browser.saved, names()], ["The Pi does not answer", 0, "a,b,c,d,e,f"]);
  await add("g");
  is("and the next change works", names(), "a,b,c,d,e,f,g");
  browser.hide(true);
  box.stations.pop();
  browser.hide(false);
  await settle();
  is("a page that is shown again reads them", live.state.stations.length, 6);
  await say("now", now({}));

  // the sign-in ends: the stream is closed, the question says 401, and the page stops
  await say("leaving", "restart");
  box.locked = true;
  open()[0].onerror();
  await pass(3000);
  live.stop();
  is("the sign-in form is not covered", [live.state.leaving, !!live.absence().title], [null, false]);
  nothing();
  await pass(100000);
  is("nothing without a sign-in", [browser.asked, open().length], [[], 0]);
  print(failed ? failed + " failed" : "done");
})().catch(function (err) { print("FAIL " + err + " " + err.stack); });
