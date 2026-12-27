// Settings > About: the project with its address and the installed version, and the sound card that the box uses.
// It only tells what is there. Looking for updates is on Updates, and what works or not on Status; both are one tap away.
const aboutScreen = (function () {
  const ASK_MS = 10000;
  let soundBox = null, timer = null;
  let output = null, problem = null;  // which kind of sound card the installer has set up, "usb" or "hat"; or why it is not known

  function fact(title, value, tone) {
    const row = el("div", "row fact-row");
    row.append(rowText(title), el("span", "row-value copy" + (tone ? " tone-" + tone : ""), value));
    return row;
  }
  // for a text that can be long: below its title, not next to it
  function longFact(title, value) {
    const row = el("div", "row");
    row.append(rowText(title, el("span", "row-sub copy", value)));
    return row;
  }
  function more(name, title) {
    const row = el("a", "row link");
    row.href = "#/settings/" + name;
    row.append(rowText(title), icon("chevron", 18));
    return row;
  }

  // ---- the project ----
  function projectLink(address) {
    const row = el("a", "row link");
    row.href = address;
    row.target = "_blank";
    row.rel = "noopener noreferrer";
    row.append(rowText("Project page", address.replace("https://", "")), icon("outside", 18));
    row.setAttribute("aria-label", "Project page, opens in a new tab");
    return row;
  }
  // info: the answer of /api/code/status, or null while it is not there. While an update runs it does not name a version.
  function projectGroups(info, error) {
    const about = group("Spotify DAC", [
      el("p", "about-text", "Turns a Raspberry Pi into a music player for your speakers or amplifier: Spotify, internet radio and AirPlay, controlled from this app."),
      info && info.repository ? projectLink(info.repository) : null,
    ]);
    const reason = error || (info && info.error);
    const rows = reason ? [longFact("Version", reason)]
      : !info ? [fact("Version", "Loading...")]
      : !info.current ? [fact("Version", "An update is running")]
      : [fact("Version", info.current), fact("Branch", info.branch), info.subject ? longFact("Last change", info.subject) : null];
    return [about, group("Installed version", [...rows, more("updates", "Updates")])];
  }

  // ---- the sound card ----
  const BITS = { S16_LE: 16, S24_LE: 24, S24_3LE: 24, S32_LE: 32 };
  // The box can have more cards (headphone jack, HDMI, a USB microphone) that it does not use.
  function usedCard(dac) {
    const cards = dac.cards.filter(function (card) {
      if (output === "usb") return card.driver === "USB-Audio";
      return card.driver !== "USB-Audio" && !/bcm2835|Headphones|hdmi/i.test(card.driver + " " + card.name);
    });
    return cards.find(function (card) { return dac.streams.some(function (s) { return s.card === card.name; }); }) || cards[0];
  }
  // The board on the pins that says its name can be another one, for example for power over the network cable.
  function soundBoard(hat) { return hat && /dac|digi|amp|audio|sound|codec/i.test(hat.product + " " + hat.maker) ? hat : {}; }
  // "44.1 kHz, 32 bit, stereo"
  function format(stream) {
    const channels = { 1: "mono", 2: "stereo" }[stream.channels] || (stream.channels ? stream.channels + " channels" : null);
    return [stream.rate / 1000 + " kHz", BITS[stream.format] ? BITS[stream.format] + " bit" : null, channels].filter(Boolean).join(", ");
  }
  function soundRows(status) {
    if (!output && problem) return [longFact("Name", problem)];
    if (!status || !output) return [fact("Name", "Loading...")];
    const dac = status.dac, card = usedCard(dac), hat = output === "hat" ? soundBoard(dac.hat) : {};
    const connection = fact("Connection", output === "usb" ? "USB" : "HAT, on the pins of the Pi");
    if (!card) return [fact("Name", "Not found", "error"), connection];
    const streams = dac.streams.filter(function (s) { return s.card === card.name; });
    const open = streams.find(function (s) { return s.rate; });
    return [
      fact("Name", hat.product || card.title || card.name), hat.maker ? longFact("Maker", hat.maker) : null, connection,
      fact("Output", open ? format(open) : "Off until music plays"),
    ];
  }
  function drawSound(status) {
    if (!soundBox) return;
    const key = JSON.stringify([output, problem, status && status.dac]);
    if (soundBox.dataset.key === key) return;  // a text that somebody selects stays
    soundBox.dataset.key = key;
    soundBox.replaceChildren(group("Sound card (DAC)", [...soundRows(status), more("status", "Status")],
      "Music keeps its own rate on the way to the sound card, up to 192 kHz. Another sound card is set up with the installer."));
  }

  return {
    title: "About",
    show(box) {
      const project = el("div"), sound = el("div");
      let known = false;  // the version; it cannot be told during an update
      soundBox = sound;
      problem = null;
      project.append(...projectGroups(null));
      box.replaceChildren(project, sound);
      drawSound(live.state.status);
      function drawProject(info, error) { if (soundBox === sound) project.replaceChildren(...projectGroups(info, error)); }
      function failed(err) { if (err.status === 401 && soundBox === sound) clearInterval(timer); }  // the sign-in is shown, and starts the app again
      function askVersion() {
        api("/api/code/status", { timeout: ASK_MS }).then(function (info) { known = !info.updating; drawProject(info); })
          .catch(function (err) { failed(err); drawProject(null, err.message); });
      }
      function askOutput() {
        api("/api/config", { timeout: ASK_MS }).then(function (config) { output = config.values.AUDIO_OUTPUT; problem = null; })
          .catch(function (err) { failed(err); problem = err.message; }).then(function () { if (soundBox === sound) drawSound(live.state.status); });
      }
      askVersion();
      askOutput();
      if (!live.state.status || !live.listening()) live.refreshStatus();
      // what is still missing; and the sound card, when the box does not tell its changes by itself
      timer = setInterval(function () {
        if (document.hidden) return;
        if (!known) askVersion();
        if (!output) askOutput();
        if (!live.listening()) live.refreshStatus();
      }, ASK_MS);
    },
    drawState(state) { drawSound(state.status); },
    hide() { soundBox = null; clearInterval(timer); },
  };
})();
