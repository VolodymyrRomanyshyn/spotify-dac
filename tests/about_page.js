// Settings > About with the answers of several boxes. The helpers of the page only collect the text. See test_about.py.
const flat = function (parts) { return parts.flat(9).filter(Boolean); };
globalThis.el = function (tag, className, text) {
  return { tag, dataset: {}, parts: text === undefined ? [] : [text], append(...more) { this.parts.push(...more); },
    replaceChildren(...more) { this.parts = more; drawn++; }, setAttribute() {}, get text() { return textOf(this); } };
};
function textOf(node) { return typeof node === "string" ? node : flat(node.parts).map(textOf).filter(Boolean).join(" | "); }
function links(node) { return typeof node === "string" ? [] : [...(node.href ? [node] : []), ...flat(node.parts).flatMap(links)]; }
globalThis.icon = function () { return el("svg"); };
globalThis.rowText = function (title, sub) { const box = el("span"); box.append(title, sub); return box; };
globalThis.group = function (title, rows, note) { const box = el("section"); box.append(title, ...rows, note); return box; };
globalThis.toast = function () {};
let code, output, drawn = 0;
globalThis.api = async function () { if (code instanceof Error) throw code; return code; };
globalThis.settingsScreen = { async loadConfig() { return { values: { AUDIO_OUTPUT: output } }; } };
globalThis.live = { state: { status: null }, listening() { return true; }, async refreshStatus() {} };

const HEADPHONES = { name: "Headphones", driver: "bcm2835_headpho", title: "bcm2835 Headphones" };
const HDMI = { name: "vc4hdmi0", driver: "vc4-hdmi", title: "vc4-hdmi-0" };
const E30 = { name: "E30", driver: "USB-Audio", title: "Topping E30" };
const HAT = { name: "IQaudIODAC", driver: "IQaudIODAC", title: "IQaudIODAC" };
const NONE = { product: null, maker: null };
const VERSION = { current: "abc1234", branch: "main", subject: "A change", repository: "https://github.com/example/spotify-dac" };
async function screen(kind, dac, info) {
  code = info || VERSION;
  output = kind;
  live.state.status = { dac: Object.assign({ streams: [], hat: NONE }, dac) };
  const box = el("div");
  aboutScreen.show(box);
  for (let i = 0; i < 5; i++) await null;
  return box;
}
function has(box, text) { if (!box.text.includes(text)) throw new Error("no \"" + text + "\" in: " + box.text); }
function hasNot(box, text) { if (box.text.includes(text)) throw new Error("\"" + text + "\" is in: " + box.text); }

(async function () {
  const stream = { card: "E30", state: "RUNNING", rate: 44100, channels: 2, format: "S24_3LE" };
  let box = await screen("usb", { cards: [HDMI, HEADPHONES, E30], streams: [{ card: "vc4hdmi0", state: "closed", rate: null }, stream] });
  has(box, "Name | Topping E30 | Connection | USB | Output | 44.1 kHz, 24 bit, stereo");
  has(box, "Version | abc1234 | Branch | main | Last change | A change");
  const page = links(box).find(function (link) { return link.href === VERSION.repository; });
  if (!page || page.target !== "_blank" || !page.rel.includes("noopener")) throw new Error("the project page does not open in a new tab");

  // the box tells a change, and nothing is drawn again without one
  const before = drawn;
  aboutScreen.drawState({ status: live.state.status });
  if (drawn !== before) throw new Error("drawn again without a change");
  aboutScreen.drawState({ status: { dac: { cards: [E30], streams: [Object.assign({}, stream, { rate: 96000, format: "ODD" })], hat: NONE } } });
  has(box, "Output | 96 kHz, stereo");
  aboutScreen.hide();
  aboutScreen.drawState({ status: { dac: { cards: [], streams: [], hat: NONE } } });
  has(box, "Topping E30");

  box = await screen("hat", { cards: [HEADPHONES, HDMI, HAT], hat: { product: "Pi-DAC PRO", maker: "IQaudIO" } });
  has(box, "Name | Pi-DAC PRO | Maker | IQaudIO | Connection | HAT, on the pins of the Pi | Output | Off until music plays");
  box = await screen("hat", { cards: [HEADPHONES, HDMI, E30, HAT] });  // the cards that the box does not use come first
  has(box, "Name | IQaudIODAC | Connection");
  box = await screen("usb", { cards: [HDMI, HEADPHONES] });
  has(box, "Name | Not found | Connection | USB");

  // no page of the project, an update, and a box that cannot say it: the sound card is there anyway
  box = await screen("usb", { cards: [E30] }, Object.assign({}, VERSION, { repository: null }));
  hasNot(box, "Project page");
  box = await screen("usb", { cards: [E30] }, { updating: true });
  has(box, "An update is running");
  box = await screen("usb", { cards: [E30] }, { error: "The project folder is not known." });
  has(box, "The project folder is not known.");
  box = await screen("usb", { cards: [E30] }, new Error("The Pi does not answer"));
  has(box, "Version | The Pi does not answer");
  has(box, "Topping E30");
  print("done");
})().catch(function (err) { print("FAILED: " + err.message); });
