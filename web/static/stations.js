// The Stations screen: "My stations" (play, add, edit, reorder, delete) and "Find new" (the built-in catalogs).
const stationsScreen = (function () {
  const root = document.getElementById("view-stations");

  const head = el("header", "screen-head");
  const heading = el("h1", "", "Stations");
  const reorderButton = textButton("Reorder", toggleReorder, "text-btn");
  const addButton = iconButton("plus", "Add a station", function () { editStation(null); }, "icon-btn accent");
  head.append(heading, reorderButton, addButton);

  const segments = el("div", "segments");
  segments.setAttribute("role", "group");
  segments.setAttribute("aria-label", "Stations");
  const mineButton = textButton("My stations", function () { app.go("stations"); }, "segment");
  const findButton = textButton("Find new", function () { app.go("stations/find"); }, "segment");
  segments.append(mineButton, findButton);

  const mine = el("div", "station-list");
  const find = el("div");
  const searchBox = el("label", "search");
  const search = el("input");
  search.type = "search";
  search.placeholder = "Rock, Kraków, classic...";
  search.setAttribute("aria-label", "Search the RMF ON and Eska stations");
  search.setAttribute("enterkeyhint", "search");
  searchBox.append(icon("search", 20), search);
  const note = el("p", "group-note", "Stations of RMF ON and Eska.");
  note.setAttribute("role", "status");
  const results = el("div", "station-list");
  find.append(searchBox, note, results);
  root.append(head, segments, mine, find);

  // ---- my stations ----
  let order = null;     // the list while it is being reordered, saved once with Done
  let mineKey = null;
  function showReorder() { reorderButton.hidden = mine.hidden || live.state.stations.length < 2; }
  function drawMine(state) {
    if (order) return;
    const radio = state.radio || {};
    const chosen = state.connecting || radio.playing;
    const key = JSON.stringify([state.stations, chosen, state.connecting, radio.reconnecting]);
    if (key === mineKey) return;
    mineKey = key;
    showReorder();
    if (!state.stations.length) {
      const empty = el("div", "empty");
      empty.append(el("p", "", "No stations yet."), textButton("Find stations", function () { app.go("stations/find"); }, "btn main"));
      mine.replaceChildren(empty);
      return;
    }
    mine.replaceChildren(...state.stations.map(function (station) {
      const on = station.id === chosen;
      const waiting = on && (state.connecting || radio.reconnecting);
      const row = el("div", "station" + (on ? " on" : ""));
      const play = el("button", "station-main");
      play.type = "button";
      play.setAttribute("aria-pressed", String(on));
      play.append(stationThumb(station), rowText(station.name, station.genre || " "));
      if (on) play.append(badge(state.connecting ? "Connecting" : radio.reconnecting ? "Reconnecting" : "Playing", waiting ? "waiting" : ""));
      play.addEventListener("click", function () {
        // the station that plays already opens the player; one that dropped is tried again at once
        if (on && !waiting) { live.setSource("radio"); app.go("playing"); } else if (!state.connecting || !on) live.playStation(station.id);
      });
      row.append(play, iconButton("more", "More for " + station.name, function () { showActions(station.id); }));
      return row;
    }));
  }

  // ---- one station: edit, move, delete ----
  function indexOf(id) { return placeOf(id, live.state.stations); }
  function showActions(id) {
    const list = live.state.stations, index = indexOf(id);
    if (index < 0) return;
    openSheet(list[index].name, [
      { label: "Edit", icon: "edit", run() { editStation(id); } },
      { label: "Move up", icon: "up", disabled: index === 0, run() { move(id, -1); } },
      { label: "Move down", icon: "down", disabled: index === list.length - 1, run() { move(id, 1); } },
      { label: "Delete", icon: "trash", danger: true, run() { remove(id); } },
    ]);
  }
  function placeOf(id, list) { return list.findIndex(function (s) { return s.id === id; }); }
  // change(list): see live.saveStations()
  async function save(change) {
    try { await live.saveStations(change); return true; } catch (err) { toast(err.message, "bad"); return false; }
  }
  function move(id, step) {
    save(function (list) {
      const index = placeOf(id, list), target = index + step;
      if (index < 0 || target < 0 || target >= list.length) return null;
      list.splice(target, 0, list.splice(index, 1)[0]);
      return list;
    });
  }
  async function remove(id) {
    const station = live.state.stations[indexOf(id)];
    if (!station) return;
    if (!await confirmAction("Delete this station?", "\"" + station.name + "\" is removed from your station list.", "Delete", true)) return;
    if (await save(function (list) { return placeOf(id, list) < 0 ? null : list.filter(function (s) { return s.id !== id; }); })) toast("Deleted");
  }

  // ---- add and edit ----
  function uniqueId(name, list) {
    const base = name.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "-")
      .replace(/^-|-$/g, "").slice(0, 50) || "station";
    let id = base;
    for (let n = 2; placeOf(id, list) >= 0; n++) id = base + "-" + n;
    return id;
  }
  function editStation(id) {
    const s = id === null ? {} : live.state.stations[indexOf(id)];
    if (!s) return;
    const address = { type: "url", maxlength: 500, autocapitalize: "off", autocorrect: "off", spellcheck: "false" };
    const name = field("Name", { value: s.name || "", maxlength: 60 });
    const url = field("Stream address", Object.assign({ value: s.url || "", placeholder: "https://..." }, address));
    const genre = field("Genre", { value: s.genre || "", maxlength: 40 });
    const logo = field("Logo address", Object.assign({ value: s.logo || "", placeholder: "https://... (optional)" }, address, { type: "text" }));
    const backup = field("Backup addresses", { rows: 3, value: (s.fallback || []).join("\n"), placeholder: "https://...", spellcheck: "false", autocapitalize: "off" },
      "One per line, up to 10. Used when the stream address does not answer.");
    openForm({
      title: id === null ? "New station" : "Edit station",
      fields: [name, url, genre, logo, backup],
      async save() {
        const record = {
          name: name.input.value.trim(), url: url.input.value.trim(), genre: genre.input.value.trim(), logo: logo.input.value.trim(),
          fallback: backup.input.value.split("\n").map(function (x) { return x.trim(); }).filter(Boolean),
        };
        if (!record.name) throw new Error("Give the station a name.");
        if (!record.url) throw new Error("Enter the stream address.");
        await live.saveStations(function (list) {
          const index = id === null ? -1 : placeOf(id, list);
          record.id = index >= 0 ? id : uniqueId(record.name, list);
          if (index >= 0) list[index] = record; else list.push(record);
          return list;
        });
      },
    });
  }

  // ---- reorder: drag the handles, or use the arrow keys on them; saved once with Done ----
  function toggleReorder() {
    if (!order) {
      order = live.state.stations.slice();
      drawReorder();
      return;
    }
    const ids = order.map(function (s) { return s.id; });
    stopReorder();
    save(function (list) {
      // a station that was added meanwhile comes last
      const at = function (s) { return ids.includes(s.id) ? ids.indexOf(s.id) : ids.length; };
      const sorted = list.slice().sort(function (a, b) { return at(a) - at(b); });
      return sorted.every(function (s, i) { return s === list[i]; }) ? null : sorted;
    });
  }
  function stopReorder() {
    order = null;
    mineKey = null;
    setText(reorderButton, "Reorder");
    mine.classList.remove("ordering");
    addButton.hidden = false;
    drawMine(live.state);
  }
  function drawReorder() {
    setText(reorderButton, "Done");
    mine.classList.add("ordering");
    addButton.hidden = true;
    mine.replaceChildren(...order.map(function (station) {
      const row = el("div", "station");
      const handle = iconButton("drag", "Move " + station.name + " with the arrow keys", function () {}, "icon-btn handle");
      const text = el("span", "station-main");
      text.append(stationThumb(station), rowText(station.name, station.genre || " "));
      row.append(text, handle);
      row.station = station;
      handle.addEventListener("keydown", function (event) {
        const step = event.key === "ArrowUp" ? -1 : event.key === "ArrowDown" ? 1 : 0;
        if (!step) return;
        event.preventDefault();
        const other = step < 0 ? row.previousElementSibling : row.nextElementSibling;
        if (other) { if (step < 0) row.after(other); else row.before(other); readOrder(); row.scrollIntoView({ block: "nearest" }); }
      });
      handle.addEventListener("pointerdown", function (event) { startDrag(event, row, handle); });
      // iOS takes a finger that rests here for a long press and ends the drag; only this stops it, not "pointerdown"
      handle.addEventListener("touchstart", function (event) { event.preventDefault(); }, { passive: false });
      handle.addEventListener("contextmenu", function (event) { event.preventDefault(); });
      return row;
    }));
  }
  function readOrder() { order = Array.from(mine.children).map(function (row) { return row.station; }); }
  let dragging = false;
  function startDrag(event, row, handle) {
    event.preventDefault();
    if (dragging || event.button) return;  // one row at a time, and not with the right mouse button
    dragging = true;
    handle.setPointerCapture(event.pointerId);
    row.classList.add("dragging");
    let y = event.clientY, frame = 0;
    const grabbed = y - row.getBoundingClientRect().top;
    function middle(node) { return node.getBoundingClientRect().top + node.offsetHeight / 2; }
    function place() {
      // The row follows the finger, and changes places when it passes the middle of a neighbour. The neighbour is what
      // moves in the page: a row that is taken out and put back would lose the finger.
      row.style.transform = "";
      const at = y - grabbed + row.offsetHeight / 2;
      while (row.previousElementSibling && at < middle(row.previousElementSibling)) row.after(row.previousElementSibling);
      while (row.nextElementSibling && at > middle(row.nextElementSibling)) row.before(row.nextElementSibling);
      row.style.transform = "translateY(" + (y - grabbed - row.getBoundingClientRect().top) + "px)";
    }
    function follow() {
      if (!row.isConnected) { end(); return; }  // the list was closed during the drag
      // near the top or the bottom of the screen the list scrolls along
      const edge = y < 110 ? -8 : y > window.innerHeight - 150 ? 8 : 0;
      if (edge) { window.scrollBy(0, edge); place(); }
      frame = requestAnimationFrame(follow);
    }
    function moved(e) { y = e.clientY; place(); }
    function end() {
      dragging = false;
      cancelAnimationFrame(frame);
      handle.removeEventListener("pointermove", moved);
      handle.removeEventListener("pointerup", end);
      handle.removeEventListener("pointercancel", end);
      row.style.transform = "";
      row.classList.remove("dragging");
      if (order) readOrder();
    }
    handle.addEventListener("pointermove", moved);
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
    frame = requestAnimationFrame(follow);
  }

  // ---- find new ----
  let searchTimer = null, asked = 0;
  async function runSearch() {
    const mineNow = ++asked;
    let data;
    try {
      data = await api("/api/radio/catalog?q=" + encodeURIComponent(search.value.trim()));
    } catch (err) { toast(err.message, "bad"); return; }
    if (mineNow !== asked) return;  // a newer search is on its way
    const count = data.results.length;
    setText(note, !count ? "No stations found." : count >= 60 ? "The first 60 stations. Search to find others." : count === 1 ? "1 station found." : count + " stations found.");
    results.replaceChildren(...data.results.map(function (found) {
      const row = el("div", "station");
      const text = el("span", "station-main");
      text.append(stationThumb(found), rowText(found.name, found.description || found.source || " "));
      const add = textButton(found.added ? "Added" : "Add", async function () {
        add.disabled = true;
        const record = { name: found.name, url: found.url, genre: found.description || "", logo: found.logo || "", fallback: found.fallback || [] };
        if (await save(function (list) { return list.concat([Object.assign({ id: uniqueId(found.name, list) }, record)]); })) { setText(add, "Added"); toast(found.name + " is in your stations"); }
        else add.disabled = false;
      }, "btn small");
      add.setAttribute("aria-label", (found.added ? "Added: " : "Add ") + found.name);
      add.disabled = found.added;
      row.append(text, add);
      return row;
    }));
  }
  search.addEventListener("input", function () {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(runSearch, 300);
  });

  return {
    draw: drawMine,
    show(rest) {
      const finding = rest === "find";
      if (order) stopReorder();
      mineButton.setAttribute("aria-pressed", String(!finding));
      findButton.setAttribute("aria-pressed", String(finding));
      mine.hidden = finding;
      find.hidden = !finding;
      drawMine(live.state);
      showReorder();
      if (finding) runSearch(); else live.loadStations();
    },
    hide() { if (order) stopReorder(); },
    busy() { return !!order; },
  };
})();
