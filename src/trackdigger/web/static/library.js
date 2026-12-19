// Library browsing: search, sort, artist filter, album grid and a small player. No framework.
(() => {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const rows = $$(".lib-table tbody tr");
  const fold = (s) => (s || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const params = new URLSearchParams(location.search);
  const state = {
    q: params.get("q") || "",
    artist: params.get("artist") || "",
    album: params.get("album") || "",
    sort: params.get("sort") || "artist",
    dir: params.get("dir") === "desc" ? -1 : 1,
    view: params.get("view") || "songs",
    genre: params.get("genre") || "",
  };
  for (const r of rows) {
    const d = r.dataset;
    r._text = fold([d.title, d.artist, d.trackArtist, d.album, d.year].join(" "));
  }

  function save() {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(state)) {
      if (k === "dir") { if (v === -1) p.set("dir", "desc"); }
      else if (v && !(k === "sort" && v === "artist") && !(k === "view" && v === "songs")) p.set(k, v);
    }
    history.replaceState(null, "", location.pathname + (p.toString() ? "?" + p : ""));
  }

  const NUMERIC = new Set(["year", "no", "length"]);
  const SORT_KEY = { genre: "genreSort" };
  function key(r, field) {
    const v = r.dataset[SORT_KEY[field] || field];
    return NUMERIC.has(field) ? Number(v) || 0 : fold(v);
  }
  function compare(a, b) {
    // Ties fall back to the natural library order: artist, album, track number, title.
    for (const f of [state.sort, "artist", "album", "no", "title"]) {
      const x = key(a, f), y = key(b, f);
      if (x < y) return f === state.sort ? -state.dir : -1;
      if (x > y) return f === state.sort ? state.dir : 1;
    }
    return 0;
  }

  function render() {
    const words = fold(state.q).split(/\s+/).filter(Boolean);
    const tbody = $(".lib-table tbody");
    let shown = 0;
    for (const r of [...rows].sort(compare)) {
      const ok = words.every((w) => r._text.includes(w))
        && (!state.artist || r.dataset.artist === state.artist)
        && (!state.album || r.dataset.album === state.album)
        && (!state.genre || r.dataset.genre === state.genre);
      r.hidden = !ok;
      shown += ok;
      tbody.appendChild(r);
    }
    for (const c of $$(".album-card")) {
      const t = fold(c.dataset.album + " " + c.dataset.artist);
      c.hidden = !(words.every((w) => t.includes(w))
        && (!state.artist || c.dataset.artist === state.artist));
    }
    $("#lib-count").textContent = shown;
    $("#lib-empty").hidden = shown > 0;
    for (const th of $$("th[data-sort]")) {
      th.classList.toggle("sorted", th.dataset.sort === state.sort);
      th.dataset.dir = th.dataset.sort === state.sort ? (state.dir === 1 ? "▲" : "▼") : "";
    }
    for (const a of $$(".lib-artists a")) {
      a.classList.toggle("active", a.dataset.artist === state.artist && (a.dataset.album || "") === (
        $$(".lib-artists a.sub").some((s) => s.dataset.album === state.album && s.dataset.artist === state.artist)
          ? state.album : ""));
    }
    $("#lib-genre").value = state.genre;
    $("#lib-songs").hidden = state.view !== "songs";
    $("#lib-albums").hidden = state.view !== "albums";
    for (const b of $$("[data-view]")) b.classList.toggle("on", b.dataset.view === state.view);
    const search = $("#lib-search");
    search.placeholder = state.album ? `In "${state.album}": search…` : "Search artist, album or title  ( / )";
    save();
  }

  $("#lib-genre").addEventListener("change", (e) => { state.genre = e.target.value; render(); });
  $("#lib-search").value = state.q;
  $("#lib-search").addEventListener("input", (e) => { state.q = e.target.value; render(); });
  for (const th of $$("th[data-sort]")) {
    th.addEventListener("click", () => {
      state.dir = state.sort === th.dataset.sort ? -state.dir : 1;
      state.sort = th.dataset.sort;
      render();
    });
  }
  for (const b of $$("[data-view]")) {
    b.addEventListener("click", () => { state.view = b.dataset.view; state.album = ""; render(); });
  }
  for (const a of $$(".lib-artists a")) {
    a.addEventListener("click", (e) => {
      e.preventDefault();
      state.artist = a.dataset.artist; state.album = a.dataset.album || ""; render();
    });
  }
  $(".lib-table").addEventListener("click", (e) => {
    const r = e.target.closest("tr");
    if (!r) return;
    if (e.target.closest(".to-artist")) {
      e.preventDefault(); state.artist = r.dataset.artist; state.album = ""; render();
    } else if (e.target.closest(".to-genre")) {
      e.preventDefault(); state.genre = r.dataset.genre; render();
    } else if (e.target.closest(".to-album")) {
      e.preventDefault(); state.artist = r.dataset.artist; state.album = r.dataset.album; render();
    } else if (e.target.closest(".play")) {
      play(r);
    }
  });
  for (const c of $$(".album-card")) {
    c.addEventListener("click", (e) => {
      e.preventDefault();
      Object.assign(state, { artist: c.dataset.artist, album: c.dataset.album, view: "songs", q: "" });
      $("#lib-search").value = "";
      render();
    });
  }
  document.addEventListener("keydown", (e) => {
    const search = $("#lib-search");
    if (e.key === "/" && document.activeElement !== search) { e.preventDefault(); search.focus(); }
    if (e.key === "Escape" && document.activeElement === search) {
      Object.assign(state, { q: "", artist: "", album: "", genre: "" }); search.value = ""; render();
    }
  });

  // Player: plays the finished MP3 and moves on to the next visible song.
  const audio = $("#player-audio");
  let current = null;
  function play(r) {
    current = r;
    $("#player").hidden = false;
    $("#player-title").textContent = r.dataset.title;
    $("#player-artist").textContent = `${r.dataset.trackArtist || r.dataset.artist} · ${r.dataset.album}`;
    $("#player-cover").src = `/library/cover/${r.dataset.id}`;
    audio.src = `/library/file/${r.dataset.id}`;
    audio.play();
    for (const x of rows) x.classList.toggle("playing", x === r);
  }
  audio.addEventListener("ended", () => {
    let next = current && current.nextElementSibling;
    while (next && next.hidden) next = next.nextElementSibling;
    if (next) play(next);
  });

  render();
})();
