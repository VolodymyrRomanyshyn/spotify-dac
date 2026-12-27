// Settings > Updates, the part of Spotify DAC, with the answers of several boxes. The helpers of the page only collect the text.
// See test_version.py.
const flat = function (parts) { return parts.flat(9).filter(Boolean); };
globalThis.el = function (tag, className, text) {
  return { tag, parts: text === undefined ? [] : [text], append(...more) { this.parts.push(...more); }, after(node) { this.next = node; },
    replaceChildren(...more) { this.parts = more; }, setAttribute() {}, set textContent(text) { this.parts = [text]; }, get textContent() { return textOf(this); } };
};
function textOf(node) {
  if (typeof node === "string") return node;
  return [node.hidden ? "" : flat(node.parts).map(textOf).filter(Boolean).join(" | "), node.next ? textOf(node.next) : ""].filter(Boolean).join(" | ");
}
globalThis.setText = function (node, text) { node.parts = text ? [text] : []; };
globalThis.group = function (title, rows) { const box = el("section"); box.append(title, ...rows); return box; };
let buttons = [], answer, asked = [], question = "", reloaded = 0, tick = null;
globalThis.textButton = function (text, press) { const button = el("button", "", text); button.press = press; buttons.push(button); return button; };
globalThis.setTimeout = function (run) { tick = run; return 1; };
globalThis.clearTimeout = function () { tick = null; };
globalThis.location = { reload() { reloaded++; } };
Date.prototype.toLocaleString = function () { return "TIME"; };
globalThis.toast = function () {};
globalThis.settingsScreen = { loadConfig: async function () { throw new Error("not here"); } };
globalThis.confirmAction = async function (title, text, yes) { question = [title, text, yes].join(" | "); return true; };
globalThis.api = async function (path, options) {
  if (path.startsWith("/api/soloist")) throw new Error("no Soloist");
  asked.push((options ? "POST " : "GET ") + path);
  return JSON.parse(JSON.stringify(answer));
};
async function settle() { for (let i = 0; i < 12; i++) await null; }
function same(what, found, wanted) { if (found !== wanted) throw new Error(what + ":\n  " + found + "\nnot\n  " + wanted); }
function has(what, text) { if (!what.includes(text)) throw new Error("no \"" + text + "\" in: " + what); }
function hasNot(what, text) { if (what.includes(text)) throw new Error("\"" + text + "\" is in: " + what); }
let host = null;
async function screen(info) {
  answer = Object.assign({ updating: false, stage: null, last_update: null, installer: false, previous: null, branch: "main", current: "aaaaaaa", latest: "aaaaaaa",
    name: "1.1.0", latest_name: "1.1.0", notes: [], commits: [], count: 0, update_available: false, checked_at: null, previous_is_newer: false }, info);
  host = el("div");
  updatesScreen.show(host);
  await settle();
  return shown();
}
function shown() { return textOf(host.parts[0]); }
async function press(text) {
  const button = buttons.find(function (b) { return !b.hidden && b.textContent.startsWith(text); });
  if (!button) throw new Error("no button " + text);
  button.press();
  await settle();
}
const NEWER = { update_available: true, latest: "bbbbbbb", latest_name: "1.2.0", count: 3, commits: ["Merge something", "b", "c"], checked_at: 100,
  notes: [{ number: "1.2.0", notes: ["The radio starts faster.", "<b>Odd</b> names."] }] };
const DONE = { state: "installed", at: 200, from: "0000000", to: "aaaaaaa", from_name: "1.0.0", to_name: "1.1.0", reason: null, notes: [{ number: "1.1.0", notes: ["New."] }] };

// updates.js comes after this file, because it draws its buttons at once: this begins when it is there
Promise.resolve().then(async function () {
  same("nothing known", await screen({}), "Spotify DAC | Not checked for updates yet. | Installed: 1.1.0. | Check for updates");
  same("up to date", await screen({ checked_at: 100 }), "Spotify DAC | Spotify DAC is up to date. | Installed: 1.1.0. Checked TIME. | Check for updates");

  // a newer version: its number and its notes, not the titles of commits
  let text = await screen(NEWER);
  same("available", text, "Spotify DAC | Spotify DAC 1.2.0 is available. | Installed: 1.1.0. The app restarts during the update. | "
    + "What is new in 1.2.0 | The radio starts faster. | <b>Odd</b> names. | Check for updates | Update to 1.2.0");
  await press("Update to");
  has(question, "Update to Spotify DAC 1.2.0? | This takes a few minutes.");
  same("asked", asked.slice(-1)[0], "POST /api/code/update");
  answer = { updating: true, stage: "backup" };
  tick();
  await settle();
  same("running", shown(), "Spotify DAC | Saving a backup... | Step 3 of 12. The app reloads at the end. | Check for updates");
  answer = Object.assign({ updating: false, branch: "main", current: "aaaaaaa", name: "1.1.0", previous: null, checked_at: 100, installer: false },
    NEWER, { last_update: { state: "failed", at: 200, reason: "No space.", works: true, from: "aaaaaaa", to: "bbbbbbb", from_name: "1.1.0", to_name: "1.2.0", notes: [] } });
  tick();
  await settle();
  has(shown(), "It did not work. No space. | Installed: 1.1.0. Tried TIME.");
  has(shown(), "Try again");
  await press("Try again");
  has(question, "Try the update again?");
  answer = { updating: false, last_update: DONE };
  tick();
  await settle();
  same("the new files are loaded", reloaded, 1);
  answer = { updating: false, last_update: { state: "failed", at: 1 }, error: "x" };  // so that the next box starts from rest
  tick();
  await settle();

  text = await screen({ last_update: DONE, checked_at: 100, previous: { version: "0000000", subject: "Merge x", name: "1.0.0" } });
  same("done", text, "Spotify DAC | Updated to 1.1.0. | Previous version: 1.0.0. Finished TIME. | What is new in 1.1.0 | New. | Check for updates | Go back to 1.0.0");
  await press("Go back to");
  same("the question", question, "Go back to 1.0.0? | Your settings and stations stay. | Go back");
  has(shown(), "Going back to the version before...");
  answer = { updating: false, last_update: { state: "failed", at: 1 }, error: "x" };
  tick();
  await settle();

  // after going back
  const back = { last_update: Object.assign({}, DONE, { from: "bbbbbbb", from_name: "1.2.0" }), previous_is_newer: true, checked_at: 100,
    previous: { version: "bbbbbbb", subject: "Merge x", name: "1.2.0" } };
  text = await screen(Object.assign({}, NEWER, back));
  has(text, "Went back to 1.1.0. | Previous version: 1.2.0. Finished TIME. | What is new in 1.2.0 | The radio starts faster.");
  has(text, "Update to 1.2.0");
  hasNot(text, "Return to");
  text = await screen(back);
  hasNot(text, "What is new");
  has(text, "Return to 1.2.0");

  // the version before has no number yet: its commit, and the title of it in the question
  text = await screen({ last_update: Object.assign({}, DONE, { from_name: "0000000" }), previous: { version: "0000000", subject: "Merge x", name: "0000000" } });
  has(text, "Previous version: 0000000.");
  await press("Go back to 0000000");
  has(question, "\u201cMerge x\u201d. Your settings");
  answer = { updating: false, last_update: { state: "failed", at: 1 }, error: "x" };
  tick();
  await settle();

  // the same number with new commits, on a branch for tests
  text = await screen(Object.assign({}, NEWER, { notes: [], branch: "work", latest_name: "1.1.0 (test version bbbbbbb)", count: 12 }));
  has(text, "Spotify DAC 1.1.0 (test version bbbbbbb) is available. | Installed: 1.1.0. Updates come from the branch work.");
  has(text, "Show changes (12) | Merge something | b | c | and 9 more");
  has(text, "Update to 1.1.0 (bbbbbbb)");

  // more than one version was missed, and one is not released
  const many = ["1", "2", "3", "4", "5", "6", "7"];
  text = await screen(Object.assign({}, NEWER, { notes: [{ number: null, notes: ["x"] }, { number: "1.3.0", notes: many }, { number: "1.2.0", notes: ["y"] }] }));
  has(text, "What is new (9) | Not released yet | x | 1.3.0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 1.2.0 | y");

  // a result from before the last check, and one of a version that is not installed any more
  same("an old result", await screen({ last_update: DONE, checked_at: 300 }), "Spotify DAC | Spotify DAC is up to date. | Installed: 1.1.0. Checked TIME. | Check for updates");
  text = await screen(Object.assign({}, back, { last_update: Object.assign({}, DONE, { to: "ccccccc", to_name: "1.3.0" }) }));
  hasNot(text, "Went back");

  // only settings were changed: that is no update
  text = await screen({ last_update: Object.assign({}, DONE, { from: "aaaaaaa", notes: [] }) });
  hasNot(text, "Updated to");
  same("an error", await screen({ error: "The project folder is not known.", name: undefined }), "Spotify DAC | The project folder is not known. | Check for updates");
  print("done");
}).catch(function (err) { print("FAILED: " + err.message); });
