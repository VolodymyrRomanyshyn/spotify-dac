// The setup page and Settings > Setup and backup, without a browser: what the page says while the box works. See test_wizard.py, which gives it the lists of the box.
function is(what, found, wanted) { if (JSON.stringify(found) !== JSON.stringify(wanted)) throw new Error(what + ": " + JSON.stringify(found) + ", not " + JSON.stringify(wanted)); }

function now(run, plan, reached) {
  const { tasks, at } = setupScreen.progress({ run: Object.assign({ kind: "setup", state: "running", stage: null, restart: false }, run) }, plan || {}, reached || 0);
  return [at, tasks.length, tasks[at][0]];
}
(function () {
  is("the cards that can be chosen", setupScreen.CARDS.map(function (card) { return card[0]; }), CARD_IDS);

  // answers that were typed earlier: not when the box has changed since then
  const typed = { state: null, mark: "a", at: Date.now() };
  is("the same box", setupScreen.fits(typed, { state: null, mark: "a" }), true);
  is("a setting was changed meanwhile", setupScreen.fits(typed, { state: null, mark: "b" }), false);
  is("too long ago", setupScreen.fits(Object.assign({}, typed, { at: 1 }), { state: null, mark: "a" }), false);
  is("a new box, after a try that failed", setupScreen.fits({ state: "new", mark: "a", at: 1 }, { state: "new", mark: "b" }), true);
  is("set up meanwhile", setupScreen.fits({ state: "new", mark: "a", at: 1 }, { state: null, mark: "a" }), false);
  is("nothing typed", setupScreen.fits(null, { state: "new", mark: "a" }), false);

  // every stage of the box has its line, in the order in which they come
  let last = 0;
  STAGES.forEach(function (stage) {
    const [at] = now({ stage }, { spotify: true, restart: true });
    if (at < last) throw new Error(stage + " goes back on the page");
    last = at;
  });
  is("it begins", now({ stage: "system" }), [0, 4, "save"]);
  is("the player is a line of its own only when it is wanted", now({ stage: "switch" }, { spotify: true }), [3, 5, "sound"]);
  is("a second phone does not know what was asked", now({ stage: "soloist" }), [2, 5, "spotify"]);
  is("the restart", now({ state: "installed", restart: true }), [3, 5, "restart"]);
  is("after the restart", now({ state: "installed" }, { restart: true }), [4, 5, "check"]);
  is("without a restart", now({ state: "installed" }), [3, 4, "check"]);
  is("a step is not undone on the page", now({ stage: "system" }, { restart: true }, 2), [2, 5, "sound"]);
  is("going back", setupScreen.progress({ run: { kind: "restore", state: "running", stage: "backup" } }, {}, 0).tasks[1][1], "Bring back the settings");

  const today = new Date(); today.setHours(9, 5, 0, 0);
  const day = 86400;
  is("today", backupScreen.when(today / 1000), "Today, 09:05");
  is("yesterday", backupScreen.when(today / 1000 - day), "Yesterday, 09:05");
  is("what it was for", backupScreen.what({ kind: "auto", before: "sound card" }), "Before: sound card");
  is("one from before", backupScreen.what({ kind: "older", before: "" }), "Saved earlier");
  const box = { card: "usb", password: true, api_key_set: true, answers: { DEVICE_NAME: "Kitchen", RADIO_ENABLED: "yes", AIRPLAY_ENABLED: "no", SPOTIFY_ENABLED: "yes",
    ACCENT_COLOR: "blue", HOTSPOT_ENABLED: "no", CASE: "none", FAN_ENABLED: "no", FAN_PIN: "21" } };
  const other = { card: "iqaudio-dacplus", password: null, api_key_set: false, answers: Object.assign({}, box.answers, { CASE: "nespi", POWER_PIN: "17", RESET_PIN: "27", LED_PIN: "14", POWER_EN_PIN: "4" }) };
  is("the same settings", backupScreen.compare(box, box).filter(function (line) { return line[2]; }), []);
  is("what is another one today", backupScreen.compare(other, box).filter(function (line) { return line[2]; }), [["Sound card", "IQaudIO DAC+ or Pro", "Now: USB DAC"],
    ["Case", "NESPi Case+", "Now: None"]]);
  is("what a backup does not have stays", backupScreen.compare(other, box).slice(3, 5), [["Key for Spotify", "Stays as it is", ""], ["Password of the app", "Stays as it is", ""]]);
  is("a new box has nothing to compare with", backupScreen.compare(other, box, true).slice(1, 5), [["Sound card", "IQaudIO DAC+ or Pro", ""], ["Play", "Radio, Spotify", ""],
    ["Key for Spotify", "None", ""], ["Password of the app", "None", ""]]);
  is("the pins of the case", backupScreen.compare(other, box).slice(-4)[0], ["Power switch", "GPIO 17", ""]);
  print("done");
})();
