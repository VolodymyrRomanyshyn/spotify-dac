// The setup: a few questions, one page for each, then the box does its work and plays a melody. A new box opens with it; later it is
// in Settings > Setup and backup. The rules for the answers are on the box (dac/wizard.py): each page asks it before the next one.
// Every page has an address (#/setup/name), so the back button of the browser works. The answers, without passwords and the key, are
// kept in this browser until the box is set up: the way to the key leads to another website.
const setupScreen = (function () {
  const page = document.getElementById("view-setup");
  const STEPS = ["name", "sound", "sources", "password", "look", "extras"];
  const DRAFT = "setup";          // the answers in the storage of the browser
  const POLL_MS = 1500, ANSWER_MS = 8000;
  const CARD_MS = 25000;          // a sound card is there a moment after the box
  const KEEP_MS = 3600000;        // how long the answers of a second setup are kept
  const FILE_BYTES = 700 * 1024, FILE_MS = 45000;  // the size as in dac/sealed.py
  const LOST_MS = 300000;         // a box that restarts is back long before
  // the ids are those of dac/soundcard.py
  const CARDS = [
    ["usb", "USB DAC", "Any DAC on a USB port, such as a Topping E30"],
    ["iqaudio-dacplus", "IQaudIO DAC+ or Pro", "Also Raspberry Pi DAC+ and DAC Pro"],
    ["hifiberry-dacplus", "HiFiBerry DAC+ or DAC2 Pro", "Also PiFi DAC+"],
    ["hifiberry-dac", "HiFiBerry DAC or MiniAmp", ""],
    ["hifiberry-digi", "HiFiBerry Digi+", "Also PiFi Digi+"],
  ];
  const MODES = [[null, "Automatic"], ["light", "Light"], ["dark", "Dark"]];
  const CASE_PINS = [["POWER_PIN", "Power switch"], ["RESET_PIN", "Reset button"], ["LED_PIN", "Light of the case"], ["POWER_EN_PIN", "Keeps the case powered"]];
  const FAN_PIN = ["FAN_PIN", "Fan"];
  const SOURCES = [["RADIO_ENABLED", "Radio"], ["AIRPLAY_ENABLED", "AirPlay"], ["SPOTIFY_ENABLED", "Spotify"]];

  let shown = null;        // the part of the address after "setup", or null while another screen is open
  let info = null;         // the answer of /api/setup
  let answers = null;      // the settings by their names, and card, lock, pins
  let secrets = {};        // what was typed: only here, never in the storage
  let backup = null;       // the file that was opened: {file, password, found}. Only here too
  let editing = false;     // a page that was opened from the last one, "Is this right?"
  let trail = [];          // the pages of this visit, for the back button
  let turn = 0;            // an answer for a page that is not open any more is dropped
  let timer = null;

  // ---- the answers ----
  function begin() {
    const v = info.answers;
    answers = { card: info.card, lock: info.state === "new" || info.password, pins: {} };
    ["DEVICE_NAME", "SPOTIFY_ENABLED", "RADIO_ENABLED", "AIRPLAY_ENABLED", "ACCENT_COLOR", "HOTSPOT_ENABLED", "CASE", "FAN_ENABLED"].forEach(function (key) { answers[key] = v[key]; });
    secrets = {};
    editing = false;
  }
  function draft() { try { return JSON.parse(store.get(DRAFT)); } catch (e) { return null; } }
  // Whether these answers are still about the box as it is. On one that is set up they only bridge the way to another page and back:
  // when a setting has changed meanwhile (the mark is another one), the page begins with the settings of now.
  function fits(kept, found) {
    if (!kept || kept.state !== found.state) return false;
    return found.state === "new" || kept.mark === found.mark && Date.now() - kept.at < KEEP_MS;
  }
  function keep(more) {
    if (answers) store.set(DRAFT, JSON.stringify(Object.assign({ state: info.state, mark: info.mark, at: Date.now(), step: shown, answers, editing }, more)));
  }
  function forget() { store.set(DRAFT, null); }
  function onPins() { return answers.card !== "" && answers.card !== "usb"; }
  function pinOf(key) { return key in answers.pins ? answers.pins[key] : info.pins[onPins() ? "hat" : "usb"][key]; }
  function isOn(key) { return answers[key] === "yes"; }
  function choose(card) {
    const before = onPins();
    answers.card = card;
    if (before !== onPins()) answers.pins = {};  // a card on the pins takes some of them
  }
  // The answers of these steps, as the box takes them.
  function given(steps) {
    const body = {};
    function add(step, values) { if (steps.includes(step)) Object.assign(body, values); }
    add("name", { DEVICE_NAME: answers.DEVICE_NAME.trim() });
    add("sound", { AUDIO_OUTPUT: answers.card === "usb" ? "usb" : "hat", AUDIO_HAT_OVERLAY: onPins() ? answers.card : "" });
    add("sources", { SPOTIFY_ENABLED: answers.SPOTIFY_ENABLED, RADIO_ENABLED: answers.RADIO_ENABLED, AIRPLAY_ENABLED: answers.AIRPLAY_ENABLED });
    if (isOn("SPOTIFY_ENABLED")) add("sources", { SOLOIST_API_KEY: secrets.SOLOIST_API_KEY || "" });
    add("password", { WEB_USE_PASSWORD: answers.lock ? "yes" : "no" });
    if (answers.lock) add("password", { WEB_PASSWORD: secrets.WEB_PASSWORD || "" });
    add("look", { ACCENT_COLOR: answers.ACCENT_COLOR });
    add("extras", { HOTSPOT_ENABLED: answers.HOTSPOT_ENABLED, CASE: answers.CASE, FAN_ENABLED: answers.FAN_ENABLED });
    if (isOn("HOTSPOT_ENABLED")) add("extras", { HOTSPOT_PASSWORD: secrets.HOTSPOT_PASSWORD || "" });
    [...(answers.CASE === "nespi" ? CASE_PINS : []), ...(isOn("FAN_ENABLED") ? [FAN_PIN] : [])].forEach(function (pin) { add("extras", { [pin[0]]: pinOf(pin[0]) }); });
    return body;
  }
  // What the box checks before the next page: the pages so far. When one answer is changed, only that page: what is wrong on another one is
  // said by the last page, where it can be corrected. The pins depend on the card.
  function toCheck(step) { return editing ? (step === "extras" ? ["sound", step] : [step]) : STEPS.slice(0, STEPS.indexOf(step) + 1); }
  // The box needs a restart for another card on the pins, and when such a card goes.
  function restarts() {
    const now = info.answers.AUDIO_OUTPUT === "hat" ? info.answers.AUDIO_HAT_OVERLAY : "usb";
    return answers.card !== now || !!(info.run && info.run.restart);
  }

  // ---- the frame of a page ----
  function goTo(name) { app.go("setup" + (name ? "/" + name : "")); }
  function goBack(name) {  // to a page of the setup, or to another screen
    if (trail[trail.length - 2] === name) history.back(); else if (name.startsWith("/")) app.go(name.slice(1)); else goTo(name);
  }
  // options: step (its number shows how far it is), back (the page before), leave (runs before going back), head, icon, tone, title, lead, body, next, onNext, buttons, second
  function draw(options) {
    const same = page.dataset.title === options.title;
    const places = "button, input, a", active = same ? Array.from(page.querySelectorAll(places)).indexOf(document.activeElement) : -1;
    const head = el("header", "wizard-head");
    if (options.back !== undefined) {
      const back = textButton("", function () { if (options.leave) options.leave(); goBack(options.back); }, "back");
      back.append(icon("back", 26), el("span", "", "Back"));
      head.append(back);
    } else head.append(el("span"));
    const at = STEPS.indexOf(options.step), counts = at >= 0 && !editing;
    head.append(el("span", "wizard-count", counts ? "Step " + (at + 1) + " of " + STEPS.length : options.head || ""), el("span"));
    const parts = [head];
    if (counts) {
      const bar = el("div", "wizard-bar");
      bar.setAttribute("aria-hidden", "true");
      STEPS.forEach(function (_, i) { bar.append(el("i", i <= at ? "on" : "")); });
      parts.push(bar);
    }
    const body = el("div", "wizard-body" + (options.icon ? " big" : "")), title = el("h1", "", options.title);
    title.tabIndex = -1;
    if (options.icon) {
      const picture = icon(options.icon, 72);
      if (options.tone) picture.classList.add(options.tone);
      body.append(picture);
    }
    body.append(title);
    if (options.lead) body.append(el("p", "wizard-lead", options.lead));
    body.append(...(options.body || []).filter(Boolean));
    const foot = el("footer", "wizard-foot"), error = el("p", "wizard-error");
    error.setAttribute("role", "alert");
    foot.append(error);
    if (options.buttons) { const two = el("div", "two"); two.append(...options.buttons); foot.append(two); }
    if (options.next) {
      const next = textButton(options.next, async function () {
        if (next.disabled) return;
        next.disabled = true;
        error.textContent = "";
        const mine = turn;
        try { await options.onNext(); } catch (err) { if (mine === turn) error.textContent = err.message; } finally { next.disabled = false; }
      }, "btn main wide");
      foot.append(next);
    }
    if (options.second) foot.append(options.second);
    page.replaceChildren(...parts, body, foot);
    page.dataset.title = options.title;
    if (!same) { window.scrollTo(0, 0); title.focus({ preventScroll: true }); }
    else if (active >= 0 && page.querySelectorAll(places)[active]) page.querySelectorAll(places)[active].focus({ preventScroll: true });
  }
  // a message goes away as soon as something is corrected; Enter in a field is the main button
  page.addEventListener("input", function () { const error = page.querySelector(".wizard-error"); if (error) error.textContent = ""; });
  page.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" || event.target.tagName !== "INPUT") return;
    event.preventDefault();
    const next = page.querySelector(".wizard-foot > .btn.main");
    if (next) next.click();
  });

  function choices(label, list, chosen, pick) {
    const rows = list.map(function (c) {
      const row = el("button", "row choice"), place = el("span", "check-place");
      row.type = "button";
      row.setAttribute("role", "radio");
      row.setAttribute("aria-checked", String(c.id === chosen));
      if (c.id === chosen) place.append(icon("check", 16));
      row.append(rowText(c.title, c.sub), place);
      row.addEventListener("click", function () { pick(c.id); redraw(); });
      return row;
    });
    const box = group(null, rows), list_ = box.querySelector(".group-rows");
    list_.setAttribute("role", "radiogroup");
    list_.setAttribute("aria-label", label);
    return box;
  }
  function secret(label, key, attributes, hint) {
    const box = field(label, Object.assign({ type: "password", value: secrets[key] || "", autocomplete: "off", autocapitalize: "off", spellcheck: "false" }, attributes), hint);
    box.input.addEventListener("input", function () { secrets[key] = box.input.value; });
    return box;
  }
  function inside(...nodes) { const box = el("div", "in-group"); box.append(...nodes); return box; }
  function onOff(title, sub, key, on, off) {
    const row = switchRow(title, sub, async function (wanted) { answers[key] = wanted ? on || "yes" : off || "no"; keep(); redraw(); });
    row.setOn(answers[key] === (on || "yes"));
    return row;
  }
  function pinRow(pin) {
    const row = el("label", "row pin-row"), box = el("input", "pin");
    box.type = "text"; box.inputMode = "numeric"; box.maxLength = 2; box.value = pinOf(pin[0]);
    box.addEventListener("input", function () { answers.pins[pin[0]] = box.value.trim(); keep(); });
    row.append(rowText(pin[1]), el("span", "row-value", "GPIO"), box);
    return row;
  }

  // ---- the questions ----
  function question(step, options) {
    const at = STEPS.indexOf(step);
    draw(Object.assign({ step, head: editing ? "Change" : "", back: editing ? "check" : at ? STEPS[at - 1] : info.state === "new" ? "" : "/settings/setup",
      next: editing ? "Done" : "Next",
      async onNext() {
        const mine = turn;
        await api("/api/setup/check", { body: { answers: given(toCheck(step)) }, timeout: ANSWER_MS });
        if (mine !== turn) return;
        if (editing) goBack("check"); else goTo(STEPS[at + 1] || "check");
      } }, options));
  }
  function capital(text) { return text.charAt(0).toUpperCase() + text.slice(1); }
  function cardName(id) { const found = CARDS.find(function (c) { return c[0] === id; }); return found ? found[1] : "Not chosen"; }
  function foundTitle(id) { const found = info.cards_found.find(function (c) { return c.id === id; }); return found ? found.title : null; }

  const pages = {
    welcome() {
      const row = el("button", "row link choice");
      row.type = "button";
      row.append(icon("plus", 26), rowText("Set up a new box", "Answer six short questions"), icon("chevron", 18));
      row.addEventListener("click", function () { goTo("name"); });
      const old = el("button", "row link choice");
      old.type = "button";
      old.append(icon("refresh", 26), rowText("Restore a backup", "Bring back the settings of a box that you had before"), icon("chevron", 18));
      old.addEventListener("click", function () { goTo("restore"); });
      draw({ title: "Set up your music box", lead: "It takes about two minutes. You can change everything later in Settings.", body: [group(null, [row, old])] });
    },
    restore() {
      const file = field("Backup file", { type: "file" }), one = field("Password of the file", { type: "password", autocomplete: "off" }, "You chose it when you downloaded the backup.");
      draw({ back: info.state === "new" ? "" : "/settings/setup", title: "Restore a backup", lead: "Choose the file that you downloaded from your box.",
        body: [inside(file, one, showPassword([one]))], next: "Look into the file", async onNext() {
          const mine = turn, chosen = file.input.files[0];
          if (!chosen) throw new Error("Choose the file first.");
          if (chosen.size > FILE_BYTES) throw new Error("This is not a backup of a music box");
          const data = await read(chosen), found = await api("/api/setup/file/look", { body: { file: data, password: one.input.value }, timeout: FILE_MS });
          const now = await api("/api/setup", { timeout: ANSWER_MS });
          if (mine !== turn) return;
          info = now;
          backup = { file: data, password: one.input.value, found };
          goTo("restore-check");
        } });
    },
    "restore-check"() {
      if (!backup) { replace("restore"); return; }  // after a reload the file must be chosen again
      const found = backup.found, isNew = info.state === "new", rows = backupScreen.compare(found, info, isNew);
      rows.push(["Stations", String(found.stations), isNew || found.stations === info.stations ? "" : "Now: " + info.stations]);
      const card = info.answers.AUDIO_OUTPUT === "hat" ? info.answers.AUDIO_HAT_OVERLAY : "usb", restart = found.card !== card;
      draw({ back: "restore", head: "Check", title: "Bring back this box?", lead: found.at ? "The backup is from: " + backupScreen.when(found.at) + "." : "", body: [group(null, rows.map(function (line) {
        const row = el("div", "row");
        row.append(rowText(line[0], line[2]), el("span", "row-value", line[1]));
        return row;
      }), (found.api_key_set || found.hotspot_password_set || found.password ? "Keys and passwords in the file come back too. " : "") +
        (found.missing.includes("SOLOIST_API_KEY") ? "The key for Spotify is not in the file. Add it later in Settings, Sources. " : "") +
        (found.missing.includes("HOTSPOT_PASSWORD") ? "The hotspot stays off, because its password is not in the file. " : "") + "The Wi-Fi stays as it is now." + (isNew ? "" : " Your list of stations is replaced."))],
      next: restart ? "Restore and restart" : "Restore", async onNext() {
        const mine = turn;
        try {
          await api("/api/setup/file/restore", { body: { file: backup.file, password: backup.password, mark: info.mark, confirm: true }, timeout: FILE_MS });
        } catch (err) {  // it may have begun, and only the answer was lost
          const now = await api("/api/setup", { timeout: ANSWER_MS }).catch(function () { return null; });
          if (!now || !now.run || now.run.kind !== "restore" || now.run.state !== "running") throw err;
        }
        if (mine !== turn) return;
        backup = null;
        store.set(DRAFT, JSON.stringify({ state: info.state, mark: info.mark, at: Date.now(), step: "work", restart }));  // the answers of before are of no use now
        goTo("work");
      } });
    },
    name() {
      const name = field("Name", { value: answers.DEVICE_NAME, maxlength: 32, autocomplete: "off", autocorrect: "off", spellcheck: "false" },
        (info.state === "new" ? "It came from Raspberry Pi Imager. " : "") + "A room is a good name too, such as Kitchen. The address of the app stays the same.");
      name.input.addEventListener("input", function () { answers.DEVICE_NAME = name.input.value; keep(); });
      question("name", { title: "What is the name of your box?", lead: "You choose this name in the Spotify app and in AirPlay.", body: [name] });
    },
    sound() {
      const missing = !info.cards_found.length;
      const list = CARDS.map(function (c) {
        const title = foundTitle(c[0]);
        return { id: c[0], title: c[1], sub: title ? el("span", "row-sub found", "Found in your box: " + title) : c[2], found: !!title };
      });
      list.sort(function (a, b) { return b.found - a.found; });
      question("sound", { title: missing ? "Which sound card do you have?" : "We found your sound card",
        lead: missing ? "The box did not recognise one. Connect a USB DAC and turn it on, or choose your card." : "The music comes out here. Is it the right one?",
        body: [choices("Sound card", list, answers.card, choose), missing ? textButton("Look again", lookAgain, "btn small") : null] });
    },
    sources() {
      const spotify = [onOff("Spotify", "Needs Spotify Premium and a key", "SPOTIFY_ENABLED")];
      if (isOn("SPOTIFY_ENABLED")) {
        spotify.push(soloistLink(), inside(secret("Soloist key", "SOLOIST_API_KEY", { maxlength: 200 },
          info.api_key_set ? "There is a key on the box. Leave this empty to keep it." : "It stays on the box and is never shown again.")));
      }
      question("sources", { title: "What do you want to play?", lead: "Turn on what you use. A source that is off is hidden in the app.",
        body: [group(null, [onOff("Internet radio", (info.stations === 1 ? "1 station is" : info.stations + " stations are") + " ready, and you can add your own", "RADIO_ENABLED"),
          onOff("AirPlay", "Music from iPhone, iPad and Mac", "AIRPLAY_ENABLED")]), group(null, spotify)] });
    },
    password() {
      const body = [choices("Password", [{ id: true, title: "Ask for a password", sub: "Recommended" },
        { id: false, title: "No password", sub: "Everyone in your network can change the settings" }], answers.lock, function (lock) { answers.lock = lock; })];
      if (answers.lock) {
        const one = secret("Password", "WEB_PASSWORD", { autocomplete: "new-password" }, info.password ? "Leave this empty to keep the one that you have." : "At least 8 characters.");
        body.push(one, showPassword([one]));
      }
      question("password", { title: "Protect the app?", lead: "The password is for this app only. It is not the one from Raspberry Pi Imager.", body });
    },
    look() {
      const modes = el("div", "segments in-row"), colours = el("div", "swatches");
      modes.setAttribute("role", "group"); modes.setAttribute("aria-label", "Light or dark");
      colours.setAttribute("role", "group"); colours.setAttribute("aria-label", "Colour");
      MODES.forEach(function (m) {
        const button = textButton(m[1], function () { theme.choose(m[0]); redraw(); }, "segment");
        button.setAttribute("aria-pressed", String(theme.choice() === m[0]));
        modes.append(button);
      });
      Object.keys(info.accents).forEach(function (name) {
        const button = textButton("", function () { answers.ACCENT_COLOR = name; preview(); redraw(); }, "swatch");
        button.style.setProperty("--swatch-light", info.accents[name][0]);
        button.style.setProperty("--swatch-dark", info.accents[name][1]);
        button.setAttribute("aria-label", capital(name));
        button.title = capital(name);
        button.setAttribute("aria-pressed", String(name === answers.ACCENT_COLOR));
        if (name === answers.ACCENT_COLOR) button.append(icon("check", 22));
        colours.append(button);
      });
      question("look", { title: "How should it look?", lead: "You see each choice at once.", body: [
        group("Light or dark", [modes], "Only on this phone or computer. Automatic follows its own setting."),
        group("Colour", [colours], "For everyone who uses this box.")] });
    },
    extras() {
      const hotspot = [onOff("Own Wi-Fi when there is no network", "Join it with your phone, and choose your new Wi-Fi", "HOTSPOT_ENABLED")];
      if (isOn("HOTSPOT_ENABLED")) {
        const one = secret("Password of this Wi-Fi", "HOTSPOT_PASSWORD", { autocomplete: "new-password", maxlength: 63 },
          info.hotspot_password_set ? "Leave this empty to keep the one that you have." : "8 to 63 characters. Write it down: you need it when the box is offline.");
        hotspot.push(inside(one, showPassword([one])));
      }
      const nespi = answers.CASE === "nespi";
      question("extras", { title: "Anything else?", lead: "Most boxes need nothing here. Just go on.", body: [
        group("Hotspot", hotspot),
        group("Case", [onOff("RetroFlag NESPi Case+", "With its power switch, reset button and light", "CASE", "nespi", "none"), ...(nespi ? CASE_PINS.map(pinRow) : [])],
          nespi && onPins() ? "Your sound card uses GPIO 2 and 3. So the wires of the power switch and the reset button must go to other pins: GPIO 17 is pin 11 of the header, GPIO 27 is pin 13." : null),
        group("Fan", [onOff("Fan on the pins", "Starts at " + info.fan.on + " °C and stops at " + info.fan.off + " °C", "FAN_ENABLED"), isOn("FAN_ENABLED") ? pinRow(FAN_PIN) : null])] });
    },
    check() {
      editing = true;
      keep();
      function line(title, value, step) {
        const row = el("button", "row");
        row.type = "button";
        row.append(rowText(title), el("span", "row-value", value), icon("chevron", 18));
        row.addEventListener("click", function () { goTo(step); });
        return row;
      }
      const play = SOURCES.filter(function (s) { return isOn(s[0]); }).map(function (s) { return s[1]; });
      const extras = [isOn("HOTSPOT_ENABLED") && "Hotspot", answers.CASE === "nespi" && "NESPi Case+", isOn("FAN_ENABLED") && "Fan"].filter(Boolean);
      const mode = MODES.find(function (m) { return m[0] === theme.choice(); })[1];
      draw({ back: { new: "extras", listen: "listen" }[info.state] || "/settings/setup", leave() { editing = false; }, head: "Check", title: "Is this right?", lead: "Tap a line to change it.", body: [group(null, [
        line("Name", answers.DEVICE_NAME, "name"), line("Sound card", cardName(answers.card), "sound"), line("Play", play.join(", ") || "Nothing", "sources"),
        line("Password", answers.lock ? "On" : "Off", "password"), line("Look", mode + ", " + answers.ACCENT_COLOR, "look"), line("Extras", extras.join(", ") || "None", "extras")],
      restarts() ? "The box restarts once for the sound card. This takes about two minutes." : "This takes about half a minute.")],
      next: "Set up the box", onNext: start });
    },
    work,
    listen() {
      draw({ icon: "quiet", title: "Now listen", lead: "Turn on your amplifier. The box plays a short melody, quietly.", next: "Play the melody",
        onNext() { melody(); goTo("hear"); }, second: textButton("Skip", finish, "text-btn") });
    },
    hear() {
      draw({ icon: "loud", title: "Do you hear it?", lead: "The melody plays through " + cardName(info.card) + ".",
        buttons: [textButton("No", function () { goTo("silent"); }, "btn"), textButton("Yes", finish, "btn main")],
        second: textButton("Play it again", function () { melody(); }, "text-btn") });
    },
    silent() {
      draw({ back: "listen", title: "No sound?", lead: "Check these first:", body: [group(null, ["Is the amplifier on, and is its right input chosen?",
        "Is the cable between the DAC and the amplifier in place?", "Is the volume of the amplifier turned up?"].map(function (text) {
        const row = el("div", "row plain-icon");
        row.append(icon("check", 20), rowText(text));
        return row;
      }))], next: "Try again", onNext() { goTo("listen"); }, second: anotherCard("Choose another sound card") });
    },
    "no-card"() {
      draw({ icon: "info", tone: "bad", title: "The sound card does not answer", lead: "Your other answers are saved. Is the card connected and switched on? Then look again.",
        next: "Look again", async onNext() {
          const mine = turn, found = await api("/api/setup", { timeout: ANSWER_MS });
          if (mine !== turn) return;
          info = found;
          if (!found.works.card) throw new Error("Still no sound card found");
          goTo("listen");
        }, second: el("div", "wizard-more") });
      page.querySelector(".wizard-more").append(anotherCard("Choose another card"), textButton("Go on without it", finish, "text-btn"));
    },
    ready() {
      const back = info.run && info.run.kind === "restore";
      const row = el("div", "row"), spotify = info.works.spotify === false;
      row.append(el("span", "copy", info.address.short));
      draw({ icon: "check", tone: "ok", title: back ? "Your settings are back" : info.answers.DEVICE_NAME + " is ready",
        lead: spotify ? "Spotify does not run yet. Is its key right? Look at Settings, Sources."
          : "Tip: add the app to the home screen of your phone. It then opens like any other app.",
        body: [group("Address of the app", [row], "For every phone and computer in your network. If it does not open, use " + info.address.full)],
        next: "Open the player", onNext() { app.go("playing"); } });
    },
  };
  function read(file) {  // as base64
    return new Promise(function (resolve, reject) {
      const reader = new FileReader();
      reader.addEventListener("load", function () { resolve(reader.result.slice(reader.result.indexOf(",") + 1)); });
      reader.addEventListener("error", function () { reject(new Error("The file cannot be read.")); });
      reader.readAsDataURL(file);
    });
  }
  function anotherCard(label) { return textButton(label, function () { begin(); editing = true; goTo("sound"); }, "text-btn"); }
  function preview() { theme.setAccent(...info.accents[answers.ACCENT_COLOR]); }
  async function lookAgain() {
    const mine = turn;
    try {
      const found = await api("/api/setup", { timeout: ANSWER_MS });
      if (mine !== turn) return;
      info = found;
      if (!info.cards_found.length) { toast("Still no sound card found"); return; }
      choose(info.cards_found[0].id);
      redraw();
    } catch (err) { toast(err.message, "bad"); }
  }

  // ---- the box works ----
  async function start() {
    const restart = restarts(), spotify = isOn("SPOTIFY_ENABLED");
    await api("/api/setup/start", { body: { answers: given(STEPS), mark: info.mark }, timeout: 20000 });
    keep({ step: "work", restart, spotify });
    goTo("work");
  }
  const STAGES = { system: "save", backup: "save", packages: "answers", user: "answers", settings: "answers", version: "answers", files: "answers", boot: "answers",
    soloist: "spotify", switch: "sound", back: "sound" };
  // What the box has to do, and which part of it is running now. since: for how long nothing but the sound card is missing
  function progress(found, plan, reached) {
    const run = found.run, restart = plan.restart || run.restart, tasks = [
      ["save", "Save the settings from before"], ["answers", run.kind === "restore" ? "Bring back the settings" : "Save your answers"],
      plan.spotify || run.stage === "soloist" ? ["spotify", "Download the Spotify player"] : null, ["sound", "Set up the sound card"],
      restart ? ["restart", "Restart the box"] : null, ["check", "Check that everything works"]].filter(Boolean);
    let now = "check";
    if (run.state === "running") now = STAGES[run.stage] || (restart ? "sound" : "check");
    else if (run.state === "installed" && run.restart) now = "restart";
    // a step is never undone on the page: with a restart the box looks twice
    const at = Math.max(tasks.findIndex(function (task) { return task[0] === now; }), Math.min(reached, tasks.length - 1), 0);
    return { tasks, at };
  }
  function work() {
    clearTimeout(timer);
    const mine = ++turn;
    const plan = draft() || {}, host = el("div");
    let rows = [], names = "", reached = 0, lostAt = null, cardSince = null, last = null;
    draw({ title: "Setting up your box", lead: "Leave the box switched on. This page goes on by itself, also after the restart.", body: [host] });
    const lead = page.querySelector(".wizard-lead"), leadText = lead.textContent;
    function paint(found, all) {
      const { tasks, at } = progress(found, plan, reached);
      reached = at;
      if (names !== JSON.stringify(tasks)) {
        names = JSON.stringify(tasks);
        rows = tasks.map(function (task) { const row = el("div", "row work"); row.append(el("span", "mark-place"), rowText(task[1])); return row; });
        host.replaceChildren(group(null, rows));
      }
      rows.forEach(function (row, i) {
        const state = all || i < at ? "done" : i === at ? "now" : "wait";
        if (row.dataset.state === state) return;
        row.dataset.state = state;
        row.className = "row work " + state;
        row.firstChild.replaceChildren(state === "done" ? icon("check", 22) : el("span", "mark"));
        if (state === "now") row.setAttribute("aria-current", "step"); else row.removeAttribute("aria-current");
      });
    }
    async function look() {
      try {
        const found = await api("/api/setup", { timeout: ANSWER_MS });
        if (mine !== turn) return;
        info = found;
        lostAt = null;
        setText(lead, leadText);
        if (!found.run) {
          if (!found.busy) { replace(""); return; }
          setText(lead, "An update is running. The setup can begin when it is finished.");
        } else if (found.run.state === "failed") { failed(); return; }
        else {
          const over = found.run.state === "installed" && !found.run.restart;
          if (over && !found.works.card) cardSince = cardSince || Date.now();
          const late = cardSince && Date.now() - cardSince > CARD_MS, done = over && (found.works.card || late);
          paint(found, over && found.works.card);
          if (done) { forget(); secrets = {}; await app.loadDevice(); if (mine === turn) replace(found.works.card ? (found.run.kind === "restore" && found.state !== "listen" ? "ready" : "listen") : "no-card"); return; }
        }
        last = found;
      } catch (err) {
        if (mine !== turn) return;
        lostAt = lostAt || Date.now();
        if (last && last.run && last.run.state === "installed") paint(last);
        if (Date.now() - lostAt > LOST_MS) setText(lead, "The box does not answer. Look whether it has power and a network. This page keeps trying.");
      }
      timer = setTimeout(look, POLL_MS);
    }
    look();
  }
  function failed() {
    const restore = info.run.kind === "restore", mine = turn, seen = JSON.stringify(info.run);
    // after a power cut it may be too early: the box finishes its work a moment after its start
    async function again() {
      try {
        const found = await api("/api/setup", { timeout: ANSWER_MS });
        if (mine !== turn) return;
        if (JSON.stringify(found.run) !== seen) { work(); return; }
      } catch (err) { /* it restarts, perhaps */ }
      if (mine === turn) timer = setTimeout(again, POLL_MS);
    }
    timer = setTimeout(again, POLL_MS);
    draw({ icon: "info", tone: "bad", title: "This did not work", lead: (info.run.reason || "") + (info.run.restart ? " The box restarts now." : " Nothing is lost."),
      next: !restore ? "Check my answers" : info.state === "new" ? "Back to the start" : "Back to Settings",
      onNext() { if (restore) { forget(); if (info.state === "new") goTo(""); else app.go("settings/setup"); } else { editing = true; goTo("check"); } },
      second: restore ? null : textButton("Try the same again", async function (event) {
        const button = event.currentTarget;  // after a reload of the page the passwords must be typed again, and the box says so
        button.disabled = true;
        try { info = await api("/api/setup", { timeout: ANSWER_MS }); await start(); work(); } catch (err) { page.querySelector(".wizard-error").textContent = err.message; button.disabled = false; }
      }, "text-btn") });
  }

  // ---- the melody, and the end ----
  let plays = false;
  async function melody() {
    if (plays) return;
    plays = true;
    try { await api("/api/setup/sound", { method: "POST" }); } catch (err) {
      if (shown === "hear") { if (err.status === 409) goTo("no-card"); else toast(err.message, "bad"); }
    } finally { plays = false; }
  }
  async function finish() {
    try {
      await api("/api/setup/done", { method: "POST" });
      info = await api("/api/setup", { timeout: ANSWER_MS });
      await app.loadDevice();
      replace("ready");
    } catch (err) { toast(err.message, "bad"); }
  }

  // ---- opening it ----
  const WITHOUT_ANSWERS = ["restore", "restore-check", "work", "listen", "hear", "silent", "no-card", "ready"];
  function redraw() { if (shown !== null && info) (pages[shown] || pages.welcome)(); }
  // Where the setup goes on, for an address without a page.
  function first() {
    const kept = draft();  // only one that fits is left
    if (info.run && info.run.state === "running") return "work";
    if (info.state === "listen") return "listen";
    if (info.state !== "new") return "check";
    if (info.run && info.run.state === "failed" && kept) return "work";  // it says why, also after a power cut
    return kept && STEPS.concat("check").includes(kept.step) ? kept.step : "";
  }
  async function show(rest) {
    const mine = ++turn, opened = shown === null || !info;
    clearTimeout(timer);
    shown = pages[rest] && rest !== "welcome" ? rest : "";
    if (trail[trail.length - 2] === shown) trail.pop(); else trail.push(shown);
    if (opened) {
      trail = [shown];
      delete page.dataset.title;
      if (!info) draw({ title: "One moment", lead: "The box is asked what it has." });
      try { info = await api("/api/setup", { timeout: ANSWER_MS }); } catch (err) {
        if (mine !== turn) return;
        info = null;
        draw({ title: "One moment", lead: err.message + ". This page keeps trying." });
        timer = setTimeout(function () { if (mine === turn) { trail = []; show(rest); } }, 3000);
        return;
      }
      if (mine !== turn) return;
      const kept = draft(), running = info.run && info.run.state === "running";
      if (!fits(kept, info) && !running) forget();
      begin();
      if (fits(kept, info) && kept.answers) { Object.assign(answers, kept.answers, kept.answers.card ? {} : { card: info.card }); editing = !!kept.editing; }
      if (running && shown !== "work") { replace("work"); return; }
    }
    // the first page is only for a new box, and there too it goes on where it was
    if (shown === "" && (opened || info.state !== "new")) {
      const target = first();
      if (target) { if (target === "check" && info.state !== "new") editing = true; replace(target); return; }
    }
    if (STEPS.includes(shown)) keep();
    if (!WITHOUT_ANSWERS.includes(shown)) preview();
    redraw();
  }
  // Another page in the place of this one, so that the back button does not lead here again.
  function replace(name) { trail = []; app.go("setup/" + name, true); }
  function hide() {
    turn++;
    clearTimeout(timer);
    if (info && info.state !== "new") forget();  // "Set up again" was left
    shown = null;
    info = answers = null;
    secrets = {};
    backup = null;
    trail = [];
    page.replaceChildren();
    if (app.device) theme.setAccent(app.device.accent_light, app.device.accent_dark);
  }

  // The new password ends the sign-in of this page in the middle of the work. Whoever has typed it is signed in again without a question.
  let signsIn = null;
  function signIn() {
    if (shown === null || !secrets.WEB_PASSWORD) return Promise.resolve(false);
    signsIn = signsIn || api("/api/login", { body: { password: secrets.WEB_PASSWORD }, timeout: 20000 })
      .then(function () { return true; }, function (err) { return err.status !== 401; })  // no answer is no wrong password: it is asked again
      .finally(function () { signsIn = null; });
    return signsIn;
  }

  return { show, hide, progress, fits, cardName, CARDS, SOURCES, CASE_PINS, signIn,
    chooses() { return shown !== null && !!answers; },       // the colour on the page is the one that is being chosen
    works() { return shown === "work"; } };                  // it says by itself that the box restarts
})();

// Settings > Setup and backup
const backupScreen = (function () {
  const ANSWER_MS = 60000, KEY = "Key for Spotify", STAYS = "Stays as it is";
  let host = null, saved = null;  // saved: where the list is
  const pad = function (number) { return String(number).padStart(2, "0"); };
  function when(at) {
    const time = new Date(at * 1000), days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(at * 1000).setHours(0, 0, 0, 0)) / 86400000);
    const day = days === 0 ? "Today" : days === 1 ? "Yesterday" : time.toLocaleDateString("en-GB", { day: "numeric", month: "long", year: days > 300 ? "numeric" : undefined });
    return day + ", " + pad(time.getHours()) + ":" + pad(time.getMinutes());
  }
  function what(backup) {
    if (backup.kind === "auto") return "Before: " + (backup.before || "a change");
    return { "by-hand": "Saved by hand", "before-restore": "Before a backup was put back" }[backup.kind] || "Saved earlier";
  }
  // [title, value] of the settings that "Go back" brings back. found: from /api/setup, or from a backup
  function lines(found) {
    const answers = found.answers, isOn = function (key) { return answers[key] === "yes"; };
    const play = setupScreen.SOURCES.filter(function (s) { return isOn(s[0]); }).map(function (s) { return s[1]; });
    const all = [["Name", answers.DEVICE_NAME], ["Sound card", setupScreen.cardName(found.card)], ["Play", play.join(", ") || "Nothing"],
      [KEY, found.api_key_set ? "Saved" : "None"], ["Password of the app", found.password === null ? STAYS : found.password ? "On" : "Off"],
      ["Colour", answers.ACCENT_COLOR[0].toUpperCase() + answers.ACCENT_COLOR.slice(1)], ["Hotspot", isOn("HOTSPOT_ENABLED") ? "On" : "Off"],
      ["Case", answers.CASE === "nespi" ? "NESPi Case+" : "None"], ["Fan", isOn("FAN_ENABLED") ? "GPIO " + answers.FAN_PIN : "None"]];
    if (answers.CASE === "nespi") setupScreen.CASE_PINS.forEach(function (pin) { all.push([pin[1], "GPIO " + answers[pin[0]]]); });
    return all;
  }
  // now: the settings of today, or, when it is a new box, nothing to compare with. What is another one then is told below its title. A key that is not in the backup is not taken away.
  function compare(found, now, isNew) {
    const today = new Map(lines(now));
    return lines(found).map(function (line) {
      const is = today.get(line[0]);
      if (line[1] === STAYS || line[0] === KEY && line[1] === "None") return [line[0], isNew || is === "None" ? "None" : STAYS, ""];
      return [line[0], line[1], !isNew && is !== undefined && is !== line[1] ? "Now: " + is : ""];
    });
  }
  function rename(backup) {
    const name = field("Name", { value: backup.title, maxlength: 40, autocomplete: "off" }, "For example: sound card e30. A backup with a name stays until you delete it.");
    openForm({ title: "Rename", fields: [name], async save() {
      list(await api("/api/setup/backups/rename", { body: { name: backup.name, title: name.input.value }, timeout: ANSWER_MS }));
    } });
  }
  async function goBack(backup) {
    if (!await confirmAction("Go back to these settings?", "Name, sound card, sources and passwords become as they were then. The stations stay. If the sound card is another one, the box restarts.", "Go back")) return;
    try { await api("/api/setup/backups", { body: { name: backup.name, confirm: true }, timeout: ANSWER_MS }); app.go("setup/work"); } catch (err) { toast(err.message, "bad"); }
  }
  async function remove(backup) {
    if (!await confirmAction("Delete this backup?", (backup.title ? backup.title + ", " : "") + when(backup.at) + ". It cannot be brought back. The box itself stays as it is.", "Delete", true)) return;
    try { list(await api("/api/setup/backups/delete", { body: { name: backup.name, confirm: true }, timeout: ANSWER_MS })); toast("Deleted"); } catch (err) { toast(err.message, "bad"); }
  }
  // Opens one backup: what is in it, and what can be done with it.
  function open(backup) {
    const inside = el("div"), actions = el("div", "backup-actions");
    inside.append(el("p", "empty", "Looking into the backup ..."));
    actions.append(...[["Go back", goBack], ["Rename", rename], ["Delete", remove]].map(function (action) {
      return textButton(action[0], function () { dialog.close(); action[1](backup); }, "btn small" + (action[1] === remove ? " bad" : ""));
    }));
    const content = el("div");
    content.append(el("p", "form-note", when(backup.at) + ". " + what(backup) + "."), actions, inside);
    const dialog = openSheet(backup.title || "Saved settings", content);
    Promise.all([api("/api/setup/backups/look", { body: { name: backup.name }, timeout: ANSWER_MS }), api("/api/setup", { timeout: ANSWER_MS })]).then(function (found) {
      inside.replaceChildren(group(null, compare(found[0], found[1]).map(function (line) {
        const row = el("div", "row");
        row.append(rowText(line[0], line[2]), el("span", "row-value", line[1]));
        return row;
      }), "Passwords and keys are never shown."));
    }).catch(function (err) { inside.replaceChildren(el("p", "empty", err.message)); });
  }
  function row(backup) {
    const line = el("button", "row");
    line.type = "button";
    line.append(rowText(backup.title || when(backup.at), (backup.title ? when(backup.at) + ". " : "") + what(backup)), icon("chevron", 18));
    line.addEventListener("click", function () { open(backup); });
    return line;
  }
  function saveRow() {
    const line = el("button", "row");
    line.type = "button";
    line.append(icon("plus", 24), rowText("Save a backup now", "Settings, passwords, stations and logins"));
    line.addEventListener("click", function () {
      const name = field("Name", { maxlength: 40, autocomplete: "off", placeholder: "sound card e30" }, "You can leave this empty. A backup with a name stays until you delete it.");
      openForm({ title: "Save a backup", fields: [name], busyText: "Saving ...", async save() {
        list(await api("/api/setup/backups/save", { body: { title: name.input.value }, timeout: 300000 }));
        toast("Saved");
      } });
    });
    return line;
  }
  function download() {
    const one = field("Password for the file", { type: "password", autocomplete: "new-password", maxlength: 200 }, "At least 8 characters. Without it nobody can open the file, not even you.");
    const closed = !!(app.device && app.device.password), own = field("Password of the app", { type: "password", autocomplete: "current-password" }, "The one that you sign in with.");
    openForm({ title: "Download", saveLabel: "Download", busyText: "The box locks the file ...", fields: closed ? [own, one, showPassword([own, one])] : [one, showPassword([one])],
      note: (closed ? "The file has your settings, stations, passwords and the key for Spotify in it, so it is locked."
        : "The file has your settings and stations in it. The key for Spotify and the password of the hotspot are left out, because the app has no password: anybody in your network could take them.") +
        " Keep it on your computer: with it, a new card becomes this box again.",
      async save() {
        const made = await api("/api/setup/file", { body: { password: one.input.value, app_password: closed ? own.input.value : "" }, timeout: ANSWER_MS });
        const link = el("a"), address = URL.createObjectURL(new Blob([Uint8Array.from(atob(made.file), function (c) { return c.charCodeAt(0); })], { type: "application/octet-stream" }));
        link.href = address;
        link.download = made.name;
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(function () { URL.revokeObjectURL(address); }, 60000);
        if (closed && made.without.length) {
          const names = made.without.map(function (key) { return key === "SOLOIST_API_KEY" ? "the key for Spotify" : "the password of the hotspot"; }).join(" and ");
          toast("Without " + names + ": it was on the box before the app had a password, or came out of a backup. Type it again in Settings, then download again.", "bad");
        }
      } });
  }
  function fileRows() {
    const down = el("button", "row"), up = el("a", "row link");
    down.type = "button";
    down.append(icon("update", 24), rowText("Download a backup", "A file for a new card"), icon("chevron", 18));
    down.addEventListener("click", async function () {
      await app.loadDevice();  // the app may have got its password after this page was opened
      download();
    });
    up.href = "#/setup/restore";
    up.append(icon("refresh", 24), rowText("Restore a file"), icon("chevron", 18));
    return [down, up];
  }
  function list(found) {
    if (!saved) return;
    saved.replaceChildren(group("Saved on the box", found.backups.length ? found.backups.map(row) : [el("p", "empty", "Nothing is saved yet.")],
      "Tap one to see what is in it. The box also saves itself before every change of the setup and before every update. It keeps the newest five of these, the newest five of yours, and all that have a name."));
  }
  return {
    title: "Setup and backup",
    show(box) {
      host = box;
      const again = el("a", "row link");
      saved = el("div");
      again.href = "#/setup";
      again.append(icon("settings", 24), rowText("Set up again", "The same questions, with your answers filled in"), icon("chevron", 18));
      box.replaceChildren(group("Setup", [again], "For a new DAC, or when something does not work."), group("Backup", [saveRow(), ...fileRows()], "A backup on the box does not help when its card breaks. A downloaded file does."), saved);
      api("/api/setup/backups").then(function (found) {
        if (host === box) list(found);
      }).catch(function (err) { if (host === box) saved.replaceChildren(el("p", "empty", "Cannot read the saved settings: " + err.message)); });
    },
    hide() { host = null; saved = null; },
    when, what, compare,
  };
})();
