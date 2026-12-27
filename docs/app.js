"use strict";

const CATS = [
  { id: "all", label: "Alle", icon: "◉", color: "#e8e0d4" },
  { id: "polizei", label: "Polizei", icon: "🚔", color: "#5b8def" },
  { id: "feuerwehr", label: "Feuerwehr", icon: "🚒", color: "#e0463c" },
  { id: "verkehr", label: "Verkehr", icon: "🚆", color: "#2bb3c0" },
  { id: "wohnen", label: "Wohnen & Bauen", icon: "🏗", color: "#d9843f" },
  { id: "politik", label: "Politik", icon: "🗳", color: "#9b72e0" },
  { id: "verwaltung", label: "Verwaltung", icon: "🏛", color: "#c9b458" },
  { id: "oeffentlich", label: "Öffentl. Leben", icon: "🌳", color: "#4cb86a" },
];
const CENTER = [52.633, 13.290];
const BOUNDS = [[52.622, 13.272], [52.646, 13.310]]; // Startausschnitt: Kern von Frohnau
const CLUSTER_PX = 38;
const REFRESH_MS = 5 * 60 * 1000;

const state = { data: null, status: null, links: null, lauf: null, cat: "all", days: 30, q: "", selected: null, view: "karte", onlyApprox: false, idFilter: null };
let map = null, layer = null;

const $ = (id) => document.getElementById(id);
const catOf = (id) => CATS.find((c) => c.id === id) || CATS[CATS.length - 1];

/* Sichere DOM-Erzeugung: Inhalte aus fremden Quellen werden nie als HTML eingefügt. */
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? u : "#");

/* ---------------------------------------------------------------- Zeit */
function parseDatum(s) {
  if (!s) return null;
  return new Date(s.length === 10 ? s + "T12:00:00" : s);
}
function fmtDate(s) {
  const d = parseDatum(s);
  return d && !isNaN(d) ? d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" }) : "";
}
function ago(iso) {
  const d = parseDatum(iso);
  if (!d || isNaN(d)) return "";
  const min = Math.round((Date.now() - d.getTime()) / 60000);
  if (min < 1) return "gerade eben";
  if (min < 60) return "vor " + min + " Min.";
  if (min < 48 * 60) return "vor " + Math.round(min / 60) + " Std.";
  return fmtDate(iso);
}
const rel = (s) => (s && s.length === 10 ? fmtDate(s) : ago(s));

/* ---------------------------------------------------------------- Daten */
async function getJson(path) {
  const res = await fetch(path, { cache: "no-store" });
  if (!res.ok) throw new Error(path + ": HTTP " + res.status);
  return res.json();
}
async function load() {
  const [d, s, l, r] = await Promise.allSettled([
    getJson("data/meldungen.json"), getJson("data/status.json"), getJson("data/links.json"), getJson("data/lauf.json"),
  ]);
  state.data = d.status === "fulfilled" ? d.value : { meldungen: [] };
  state.status = s.status === "fulfilled" ? s.value : { quellen: [] };
  if (l.status === "fulfilled") state.links = l.value;
  state.lauf = r.status === "fulfilled" ? r.value.letzter_lauf : null;
  renderAll();
}

function base() {
  const cutoff = state.days ? Date.now() - state.days * 864e5 : 0;
  const q = state.q.trim().toLowerCase();
  return (state.data.meldungen || []).filter((m) => {
    if (cutoff && m.quelle !== "viz") { const d = parseDatum(m.datum); if (d && d.getTime() < cutoff) return false; }
    if (q && !(m.titel + " " + (m.text || "") + " " + (m.ort || "")).toLowerCase().includes(q)) return false;
    if (state.idFilter && !state.idFilter.has(m.id)) return false;
    return !state.onlyApprox || m.lat == null;
  });
}
const visible = () => base().filter((m) => state.cat === "all" || m.kategorie === state.cat);

/* ---------------------------------------------------------------- Rendern */
function renderAll() {
  renderStand(); renderChips(); renderList(); renderMap(); renderDetail(); renderSources();
}

function renderStand() {
  const n = (state.data.meldungen || []).length;
  const t = state.lauf || (state.status && state.status.letzter_lauf);
  $("stand").textContent = t ? "geprüft " + ago(t) + " · " + n + " Meldungen" : n + " Meldungen";
}

function renderChips() {
  const items = base();
  const box = $("chips");
  box.replaceChildren(...CATS.map((c) => {
    const n = c.id === "all" ? items.length : items.filter((m) => m.kategorie === c.id).length;
    return h("button", { class: "chip", style: "--c:" + c.color, "aria-pressed": String(state.cat === c.id), onclick: () => { state.cat = c.id; state.idFilter = null; selectItem(null); renderAll(); } },
      c.icon + " " + c.label, h("span", { class: "n" }, n));
  }));
}

function renderList() {
  const items = visible();
  $("count").textContent = "(" + items.length + ")";
  const box = $("list");
  box.replaceChildren();
  if (state.onlyApprox || state.idFilter) {
    box.append(h("div", { class: "banner" },
      h("span", null, state.idFilter ? "Meldungen an diesem Ort" : "Nur Meldungen ohne genauen Ort"),
      h("button", { onclick: () => { state.onlyApprox = false; state.idFilter = null; renderAll(); } }, "Alle zeigen")));
  }
  if (!items.length) {
    const total = (state.data.meldungen || []).length;
    box.append(h("div", { class: "empty" }, total
      ? "Keine Meldungen für diese Filter."
      : "Noch keine Meldungen. Der Collector läuft regelmäßig; sobald er Treffer mit Frohnau-Bezug findet, erscheinen sie hier."));
    return;
  }
  for (const m of items) {
    const c = catOf(m.kategorie);
    box.append(h("button", { class: "card", style: "--c:" + c.color, "aria-current": String(state.selected === m.id), onclick: () => selectItem(m.id, { fly: true, toMap: true }) },
      h("div", { class: "meta" }, h("span", { class: "cat" }, c.icon + " " + c.label), h("span", null, rel(m.datum))),
      h("h3", null, m.titel),
      m.text ? h("p", null, m.text.length > 150 ? m.text.slice(0, 150).trimEnd() + " …" : m.text) : null,
      h("div", { class: "ort" }, m.lat != null ? "📍 " + (m.ort || "Frohnau") : "📍 Ort ungefähr (Ortsteil Frohnau)")));
  }
}

function initMap() {
  if (!window.L) { $("maperror").hidden = false; return; }
  map = L.map("map", { zoomControl: true });
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>-Mitwirkende',
  }).addTo(map);
  map.fitBounds(BOUNDS);
  layer = L.layerGroup().addTo(map);
  map.on("click", () => selectItem(null));
  map.on("zoomend", () => renderMap());
}

function pinIcon(m, selected) {
  const c = catOf(m.kategorie), s = selected ? 32 : 24;
  return L.divIcon({ className: "", iconSize: [s, s], iconAnchor: [s / 2, s / 2],
    html: '<div class="pin' + (selected ? " sel" : "") + '" style="--c:' + c.color + ";width:" + s + "px;height:" + s + 'px">' + c.icon + "</div>" });
}

/* Pins, die auf dem Bildschirm zu nah beieinander liegen, werden zu einer Gruppe zusammengefasst. */
function clusterItems(items) {
  const z = map.getZoom();
  const groups = [];
  for (const m of items) {
    const p = map.project([m.lat, m.lng], z);
    let g = groups.find((c) => Math.hypot(c.x - p.x, c.y - p.y) < CLUSTER_PX);
    if (!g) { g = { x: p.x, y: p.y, items: [] }; groups.push(g); }
    g.items.push(m);
    // ausgewählter Eintrag bleibt immer einzeln sichtbar
  }
  return groups;
}

function renderMap() {
  if (!map) return;
  layer.clearLayers();
  const items = visible();
  const located = items.filter((x) => x.lat != null);
  for (const g of clusterItems(located)) {
    const sel = g.items.find((m) => m.id === state.selected);
    if (g.items.length === 1 || sel) {
      const singles = sel ? [sel] : g.items;
      for (const m of singles) {
        L.marker([m.lat, m.lng], { icon: pinIcon(m, state.selected === m.id), zIndexOffset: state.selected === m.id ? 1000 : 0, keyboard: false })
          .on("click", (e) => { L.DomEvent.stopPropagation(e); selectItem(m.id, { fly: true }); })
          .addTo(layer);
      }
      if (sel && g.items.length > 1) addCluster(g.items.filter((m) => m !== sel), 0);
      continue;
    }
    addCluster(g.items, 0);
  }
  const vague = items.filter((x) => x.lat == null);
  if (vague.length) {
    L.marker(CENTER, { zIndexOffset: -500, icon: L.divIcon({ className: "", iconSize: [34, 34], iconAnchor: [17, 17],
      html: '<div class="pin vague" style="width:34px;height:34px">' + vague.length + "</div>" }), keyboard: false })
      .on("click", (e) => { L.DomEvent.stopPropagation(e); state.onlyApprox = true; setView("liste"); renderAll(); })
      .addTo(layer);
  }
}

function addCluster(list, offset) {
  const lat = list.reduce((a, m) => a + m.lat, 0) / list.length;
  const lng = list.reduce((a, m) => a + m.lng, 0) / list.length;
  const counts = {};
  list.forEach((m) => { counts[m.kategorie] = (counts[m.kategorie] || 0) + 1; });
  const top = Object.keys(counts).sort((a, b) => counts[b] - counts[a])[0];
  const color = catOf(top).color;
  L.marker([lat, lng], { zIndexOffset: 200 + offset, keyboard: false, icon: L.divIcon({ className: "", iconSize: [38, 38], iconAnchor: [19, 19],
    html: '<div class="pin cluster" style="--c:' + color + ';width:38px;height:38px">' + list.length + "</div>" }) })
    .on("click", (e) => {
      L.DomEvent.stopPropagation(e);
      const same = list.every((m) => m.lat === list[0].lat && m.lng === list[0].lng);
      if (same || map.getZoom() >= 18) {
        state.idFilter = new Set(list.map((m) => m.id));
        setView("liste"); renderAll();
      } else {
        map.fitBounds(L.latLngBounds(list.map((m) => [m.lat, m.lng])), { padding: [60, 60], maxZoom: 18 });
      }
    })
    .addTo(layer);
}

function renderDetail() {
  const box = $("detail");
  const m = (state.data.meldungen || []).find((x) => x.id === state.selected);
  if (!m) { box.hidden = true; return; }
  const c = catOf(m.kategorie);
  box.style.setProperty("--c", c.color);
  box.replaceChildren(
    h("button", { class: "close", "aria-label": "Schließen", onclick: () => selectItem(null) }, "×"),
    h("div", { class: "meta" }, h("span", { class: "cat" }, c.icon + " " + c.label), " · " + rel(m.datum)),
    h("h2", null, m.titel),
    m.text ? h("p", null, m.text) : null,
    h("div", { class: "facts" },
      h("span", null, m.lat != null ? "📍 " + (m.ort || "Frohnau") : "📍 Ort nur ungefähr (Ortsteil Frohnau)"),
      h("span", null, "Quelle: " + m.quelle_name),
      m.gueltig_bis ? h("span", null, "gültig bis " + fmtDate(m.gueltig_bis)) : null),
    h("a", { class: "go", href: safeUrl(m.url), target: "_blank", rel: "noopener noreferrer" }, "Zur Quelle ↗"));
  box.hidden = false;
}

function renderSources() {
  const box = $("sources");
  box.replaceChildren(h("div", { class: "sec" }, "Datenquellen des Radars"));
  const quellen = (state.status && state.status.quellen) || [];
  if (!quellen.length) box.append(h("div", { class: "empty" }, "Noch kein Collector-Lauf. Sobald er einmal gelaufen ist, steht hier der Zustand jeder Quelle."));
  const label = { ok: "aktiv", fehler: "Fehler", deaktiviert: "aus" };
  for (const s of quellen) {
    const st = s.status || "unbekannt";
    box.append(h("div", { class: "src" },
      h("div", { class: "row" }, h("a", { href: safeUrl(s.url), target: "_blank", rel: "noopener noreferrer" }, s.name), h("span", { class: "badge " + st }, label[st] || "offen")),
      st === "ok" ? h("div", { class: "info" }, (s.gefunden ?? 0) + " gefunden · " + (s.relevant ?? 0) + " mit Frohnau-Bezug · zuletzt ok " + ago(s.zuletzt_ok)) : null,
      s.fehler ? h("div", { class: "err" }, s.fehler) : null,
      st !== "ok" && s.zuletzt_ok ? h("div", { class: "info" }, "zuletzt ok " + ago(s.zuletzt_ok)) : null,
      s.hinweis ? h("div", { class: "info" }, s.hinweis) : null));
  }
  if (state.links) {
    box.append(h("div", { class: "sec", style: "margin-top:20px" }, "Linksammlung Frohnau"));
    for (const c of CATS.slice(1)) {
      const list = state.links.filter((l) => l.cat === c.id);
      if (!list.length) continue;
      box.append(h("div", { class: "info", style: "margin:12px 0 2px;color:" + c.color }, c.icon + " " + c.label),
        h("ul", { class: "links" }, list.map((l) => h("li", null, h("a", { href: safeUrl(l.url), target: "_blank", rel: "noopener noreferrer" }, l.name)))));
    }
  }
  box.append(h("p", { class: "hint" }, "Das Radar zeigt nur Titel, Kurzauszug und Link. Inhalte gehören den jeweiligen Herausgebern. Automatisch erstellt, ohne Gewähr auf Vollständigkeit oder Richtigkeit. Im Notfall: 110 / 112."));
}

/* ---------------------------------------------------------------- Interaktion */
function selectItem(id, opts) {
  opts = opts || {};
  state.selected = id;
  const m = id && (state.data.meldungen || []).find((x) => x.id === id);
  if (opts.toMap) setView("karte");
  renderList(); renderMap(); renderDetail();
  if (m && opts.fly && map && m.lat != null) {
    setTimeout(() => { map.invalidateSize(); map.flyTo([m.lat, m.lng], Math.max(map.getZoom(), 16), { duration: 0.8 }); }, 60);
  }
}

function setView(v) {
  state.view = v;
  document.body.dataset.view = v;
  const tab = v === "quellen" ? "quellen" : "liste";
  $("list").hidden = tab !== "liste";
  $("sources").hidden = tab !== "quellen";
  document.querySelectorAll(".tabbar button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
  document.querySelectorAll(".ptabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
  if (v === "karte" && map) setTimeout(() => map.invalidateSize(), 50);
}

function init() {
  document.querySelectorAll(".tabbar button").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
  document.querySelectorAll(".ptabs button").forEach((b) => b.addEventListener("click", () => setView(b.dataset.tab)));
  $("search").addEventListener("input", (e) => { state.q = e.target.value; renderChips(); renderList(); renderMap(); });
  $("days").addEventListener("change", (e) => { state.days = parseInt(e.target.value, 10); renderAll(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") selectItem(null); });
  state.data = { meldungen: [] };
  initMap();
  setView("karte");
  load().catch((e) => { $("stand").textContent = "Daten nicht erreichbar"; console.error(e); });
  setInterval(() => load().catch(() => {}), REFRESH_MS);
}

init();
