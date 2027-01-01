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
/* Orte: Schalter oben. bus = Ort ohne Bahnhof, stop ist dann eine Bushaltestelle. center = Sammelpunkt für Meldungen ohne genauen Ort, bounds = Kartenausschnitt, stop = VBB-Haltestelle. */
const ORTE = {
  frohnau: { name: "Frohnau", plz: "13465", center: [52.633, 13.290], bounds: [[52.622, 13.272], [52.646, 13.310]], stop: "900092201",
    nord: "Richtung Oranienburg", links: [
      ["Abfahrtstafel Berlin-Frohnau (DB)", "https://www.bahnhof.de/berlin-frohnau/abfahrt"],
      ["S Frohnau bei der BVG", "https://www.bvg.de/de/verbindungen/stationsuebersicht/s-frohnau"],
      ["Bahnhof Frohnau und aktuelle Störungen (S-Bahn Berlin)", "https://sbahn.berlin/en/plan-a-journey/rail-stations/frohnau/"]] },
  hermsdorf: { name: "Hermsdorf", plz: "13467", center: [52.616, 13.312], bounds: [[52.605, 13.290], [52.626, 13.328]], stop: "900093201",
    nord: "Richtung Frohnau / Oranienburg", links: [
      ["Abfahrtstafel Berlin-Hermsdorf (DB)", "https://www.bahnhof.de/berlin-hermsdorf/abfahrt"],
      ["S Hermsdorf bei der BVG", "https://www.bvg.de/de/verbindungen/stationsuebersicht/s-hermsdorf"],
      ["Bahnhof Hermsdorf und aktuelle Störungen (S-Bahn Berlin)", "https://sbahn.berlin/en/plan-a-journey/rail-stations/hermsdorf/"]] },
  glienicke: { name: "Glienicke", plz: "16548", center: [52.6325, 13.325], bounds: [[52.6235, 13.303], [52.642, 13.360]], stop: "900200034",
    bus: "Glienicke, Kirche", notdienst: "16548-Glienicke", links: [
      ["Fahrplanänderungen der Oberhavel Verkehrsgesellschaft (OVG)", "https://www.ovg-online.de/fahrplan-tickets/fahrplanaenderungen/"],
      ["Störungen und Notfälle bei der OVG", "https://www.ovg-online.de/service/kundenportal/notfaelle/"]] },
};
const CLUSTER_PX = 38;
const REFRESH_MS = 5 * 60 * 1000;

const state = { data: null, status: null, links: null, lauf: null, cat: "all", days: 30, q: "", selected: null, view: "karte", onlyApprox: null, idFilter: null, termine: false, orte: Object.keys(ORTE) };
let map = null, layer = null, orteLayer = null;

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
/* Ortsteile einer Meldung; ältere Daten ohne Angabe stammen alle aus Frohnau. */
const orteVon = (m) => (m.orte && m.orte.length ? m.orte : ["frohnau"]);
const ortsnamen = (ids) => ids.map((o) => (ORTE[o] || { name: o }).name).join(" / ");
const imOrt = (m) => orteVon(m).some((o) => state.orte.includes(o));
const ortMeldungen = () => (state.data.meldungen || []).filter((m) => imOrt(m) && !veralteteStoerung(m));

/* Störungen bei S-Bahn und Bus gelten nur kurz. Sie verschwinden nach der letzten betroffenen Fahrt (fahrt_bis) oder dem amtlichen
   Ende (gueltig_bis). Ist der Stand der Quelle zu alt, weil Läufe ausfallen, verschwinden auch die ohne amtliches Ende. */
const STOERUNG_MAX_MIN = 60;
const istStoerung = (m) => m.quelle.startsWith("sbahn");
function quellenStand(id) {
  const st = state.status || {}, q = (st.quellen || []).find((x) => x.id === id);
  if (q && q.status !== "ok") return q.zuletzt_ok || null; // letzter Abruf ging schief: der letzte gute zählt
  return state.lauf || st.letzter_lauf || null;
}
function standVeraltet(id) {
  const d = parseDatum(quellenStand(id));
  return !!d && Date.now() - d.getTime() > STOERUNG_MAX_MIN * 60000;
}
function veralteteStoerung(m) {
  if (!istStoerung(m)) return false;
  const ende = parseDatum(m.fahrt_bis || m.gueltig_bis);
  if (ende && ende.getTime() < Date.now()) return true;
  return !(m.gueltig_bis && !m.fahrt_bis) && standVeraltet(m.quelle);
}
/* Hinweis statt Stille: Ohne ihn sähe "nichts zu sehen" wie "keine Störung" aus. */
function stoerungsHinweis() {
  const alt = ((state.status || {}).quellen || []).filter((q) => istStoerung({ quelle: q.id }) && q.status !== "deaktiviert" && imOrt({ orte: q.orte }) && standVeraltet(q.id));
  if (!alt.length) return null;
  return "⚠ Störungen bei S-Bahn und Bus (" + ortsnamen([...new Set(alt.flatMap((q) => q.orte || []))]) + "): letzter Stand " + ago(quellenStand(alt[0].id)).replace(/\.$/, "") + ". Veraltete Meldungen sind ausgeblendet, aktuelle Abfahrten stehen unter „Service“.";
}
/* Sammelpunkt einer Meldung ohne genauen Ort: der erste eingeschaltete Ortsteil, zu dem sie gehört. */
const sammelOrt = (m) => orteVon(m).find((o) => state.orte.includes(o));
function ortZeile(m) {
  const namen = ortsnamen(orteVon(m));
  if (m.lat == null) return "📍 Ort ungefähr (" + namen + ")";
  return "📍 " + (m.ort ? m.ort + (orteVon(m).every((o) => m.ort.includes(ORTE[o] ? ORTE[o].name : o)) ? "" : " · " + namen) : namen);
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

/* Termine: Der Collector speichert erkannte Veranstaltungsdaten (m.termine, ISO-Tage). Der nächste, der noch aussteht, wird hier bestimmt. */
const todayIso = () => new Date().toLocaleDateString("sv-SE"); // JJJJ-MM-TT in Ortszeit des Geräts
function nextTermin(m) {
  if (!m.termine || !m.termine.length) return null;
  const t = todayIso();
  return m.termine.find((d) => d >= t) || null;
}
function fmtTermin(iso, zeit) {
  const d = new Date(iso + "T12:00:00");
  if (isNaN(d)) return "";
  const wd = d.toLocaleDateString("de-DE", { weekday: "short" }).replace(".", "");
  const dm = String(d.getDate()).padStart(2, "0") + "." + String(d.getMonth() + 1).padStart(2, "0") + ".";
  const year = d.getFullYear() !== new Date().getFullYear() ? d.getFullYear() : "";
  const diff = Math.round((d - new Date(todayIso() + "T12:00:00")) / 864e5);
  const lead = diff === 0 ? "heute · " : diff === 1 ? "morgen · " : "";
  return "📅 " + lead + wd + " " + dm + year + (zeit ? " · " + zeit : "");
}
/* Zeitraum für Termine: so viele Tage nach vorn (0 = Alle). Für Meldungen ohne kommenden Termin gilt er nach hinten. */
function terminInZeitraum(m) {
  const t = nextTermin(m);
  if (!t) return false;
  if (!state.days) return true;
  const diff = Math.round((new Date(t + "T12:00:00") - new Date(todayIso() + "T12:00:00")) / 864e5);
  return diff <= (state.days === 1 ? 0 : state.days);
}
/* Zeitraum „Heute“ meint den Kalendertag, nicht die letzten 24 Stunden: Meldungen und Termine mit dem heutigen Datum
   und was gerade gilt (amtliche Warnungen, Störungen). Ältere Dauerbaustellen bleiben hier weg. */
function vonHeute(m) {
  if (istStoerung(m) || m.quelle.startsWith("nina") || (m.termine || []).includes(todayIso())) return true;
  const d = parseDatum(m.datum);
  const heute = !!d && !isNaN(d) && d.toLocaleDateString("sv-SE") === todayIso();
  return heute && !(nextTermin(m) && m.termin_zeit); // Kalendereinträge zählen am Tag der Veranstaltung
}
/* Laufende Baustelle: hat begonnen und das (geplante) Ende steht noch bevor. Sie bleibt in jedem Zeitraum sichtbar. */
const bauEnde = (m) => (m.kategorie === "verkehr" && !m.quelle.startsWith("sbahn") ? m.laeuft_bis || m.gueltig_bis || null : null);
function laeuft(m) {
  const ende = parseDatum(bauEnde(m)), beginn = parseDatum(m.datum);
  return !!ende && ende.getTime() >= Date.now() - 432e5 && !!beginn && beginn.getTime() <= Date.now();
}
const bauZeile = (m) => (laeuft(m) ? "🚧 läuft voraussichtlich bis " + fmtDate(bauEnde(m).slice(0, 10)) : null);
const terminLine = (m) => { const t = nextTermin(m); return t ? fmtTermin(t, m.termin_zeit) : null; };

/* ---------------------------------------------------------------- Daten */
async function getJson(path) {
  const res = await fetch(path, { cache: "no-store" });
  if (!res.ok) throw new Error(path + ": HTTP " + res.status);
  return res.json();
}
async function load() {
  const [d, s, l, r, o, osm, halt] = await Promise.allSettled([
    getJson("data/meldungen.json"), getJson("data/status.json"), getJson("data/links.json"), getJson("data/lauf.json"), getJson("data/orte.json"), getJson("data/orte_osm.json"), getJson("data/haltestellen.json"),
  ]);
  state.data = d.status === "fulfilled" ? d.value : { meldungen: [] };
  state.status = s.status === "fulfilled" ? s.value : { quellen: [] };
  if (l.status === "fulfilled") state.links = l.value;
  state.festeOrte = festeOrteZusammen(o.status === "fulfilled" ? o.value : {}, osm.status === "fulfilled" ? osm.value : {});
  if (halt.status === "fulfilled") state.haltestellen = halt.value.haltestellen || [];
  state.lauf = r.status === "fulfilled" ? r.value.letzter_lauf : null;
  if (d.status === "fulfilled") merkeBesuch();
  renderAll();
}

/* Neu seit dem letzten Besuch. Gespeichert wird nur in diesem Browser: basis = Meldungen, die beim letzten Besuch schon da waren,
   gesehen = zuletzt angezeigter Stand. Nach 30 Minuten Pause beginnt ein neuer Besuch, ein Neuladen zwischendurch löscht die Markierung nicht. */
const BESUCH_PAUSE_MIN = 30, BESUCH_KEY = "frohnau-radar-besuch";
function merkeBesuch() {
  if (document.hidden && state.besuch) return; // Seite liegt im Hintergrund: niemand hat etwas gesehen
  const ids = (state.data.meldungen || []).map((m) => m.id), jetzt = Date.now();
  if (!ids.length) return;
  let b = state.besuch;
  try { b = JSON.parse(localStorage.getItem(BESUCH_KEY)) || b; } catch (e) { /* Speicher gesperrt oder Eintrag unlesbar */ }
  if (!b || !Array.isArray(b.basis) || !Array.isArray(b.gesehen)) b = { basis: ids, gesehen: ids, davor: null }; // erster Besuch: nichts markieren
  else if (jetzt - b.zuletzt > BESUCH_PAUSE_MIN * 60000) b = { basis: b.gesehen, gesehen: ids, davor: b.zuletzt };
  speichereBesuch({ ...b, gesehen: ids, zuletzt: jetzt });
}
function speichereBesuch(b) {
  state.besuch = b;
  state.bekannt = new Set(b.basis);
  try { localStorage.setItem(BESUCH_KEY, JSON.stringify(b)); } catch (e) { /* gilt nur bis zum Neuladen */ }
}
const istNeu = (m) => !!state.bekannt && !state.bekannt.has(m.id);
function allesGelesen() {
  neuAus();
  if (state.besuch) speichereBesuch({ ...state.besuch, basis: (state.data.meldungen || []).map((m) => m.id) });
  renderAll();
}
/* „Nur neue“ ist ein Schalter: Ein zweiter Druck stellt Suche, Kategorie, Termine und Ansicht wieder so her wie davor.
   Was man währenddessen selbst an Suche oder Kategorie ändert, bleibt. */
function zeigeNeue() {
  if (state.nurNeu) { neuAus(); renderAll(); return; }
  const { cat, termine, q, view } = state;
  state.vorNeu = { cat, termine, q, view };
  Object.assign(state, { nurNeu: true, cat: "all", termine: false, idFilter: null, onlyApprox: null, q: "" });
  $("search").value = "";
  selectItem(null); setView("liste"); renderAll();
}
function neuAus() {
  const v = state.vorNeu;
  if (state.nurNeu && v) {
    Object.assign(state, { cat: v.cat, termine: v.termine, q: v.q });
    $("search").value = v.q;
    if (state.view === "liste" && v.view === "karte") setView("karte");
  }
  state.nurNeu = false; state.vorNeu = null;
}

/* Filter, die kein eigener Knopf anzeigt. Der Hinweis steht über der Liste und auf der Karte. */
function sonderFilter() {
  if (state.idFilter) return "Meldungen an diesem Ort";
  if (state.onlyApprox) return "Nur Meldungen ohne genauen Ort (" + ortsnamen([state.onlyApprox]) + ")";
  return null;
}
const ohneSonderFilter = () => { state.idFilter = null; state.onlyApprox = null; };
const START_TAGE = 30;
const istGefiltert = () => state.orte.length < Object.keys(ORTE).length || state.cat !== "all" || !!state.q.trim() || state.days !== START_TAGE || state.termine || !!state.nurNeu || !!sonderFilter();
function zuruecksetzen() {
  ohneSonderFilter();
  Object.assign(state, { nurNeu: false, vorNeu: null, cat: "all", termine: false, q: "", days: START_TAGE, selected: null, kartenStand: null,
    orte: Object.keys(ORTE), zeigeApo: false, zeigeLade: false, zeigeHalt: false });
  $("search").value = ""; $("days").value = String(START_TAGE);
  try { localStorage.setItem("frohnau-radar-tage", String(START_TAGE)); localStorage.setItem("frohnau-radar-orte-2", state.orte.join(",")); } catch (e) { /* Speicher gesperrt */ }
  renderAll(); zeigeOrte();
  if (state.view === "sbahn") loadSbahn();
}
function renderFilterHinweis() {
  $("zurueck").hidden = !istGefiltert();
  $("neu").setAttribute("aria-pressed", String(!!state.nurNeu));
  const text = sonderFilter() || (state.nurNeu ? "Nur neue Meldungen" : null), box = $("kartenhinweis");
  box.hidden = !text;
  if (text) box.replaceChildren(h("span", null, text), h("button", { type: "button", onclick: () => { ohneSonderFilter(); neuAus(); renderAll(); } }, "Alle zeigen"));
}
let hinweisTimer = null;
function kurzHinweis(text) {
  $("kurz").textContent = text; $("kurz").hidden = false;
  clearTimeout(hinweisTimer);
  hinweisTimer = setTimeout(() => { $("kurz").hidden = true; }, 2500);
}

/* Frohnau steht fest in orte.json, Hermsdorf und Glienicke holt der Collector aus OpenStreetMap (orte_osm.json).
   Was in beiden steht (weniger als etwa 12 m auseinander), wird nur einmal gezeigt. */
function festeOrteZusammen(fest, osm) {
  const out = {};
  for (const key of ["apotheken", "laden"]) {
    const a = fest[key] || [];
    const nah = (x, y) => Math.abs(x.lat - y.lat) < 0.00011 && Math.abs(x.lng - y.lng) < 0.00018;
    out[key] = [...a, ...(osm[key] || []).filter((x) => !a.some((y) => nah(x, y)))];
  }
  return out;
}
const festeOrteHier = (key) => ((state.festeOrte || {})[key] || []).filter(imOrt);

function base() {
  const cutoff = state.days ? Date.now() - state.days * 864e5 : 0;
  const q = state.q.trim().toLowerCase();
  return ortMeldungen().filter((m) => {
    const hatTermin = !!nextTermin(m);
    if (state.nurNeu && !istNeu(m)) return false;
    if (state.termine && !terminInZeitraum(m)) return false;
    if (state.days === 1) { if (!vonHeute(m)) return false; }
    else if (laeuft(m)) { /* unabhängig vom Zeitraum zeigen */ }
    else if (hatTermin) { if (!terminInZeitraum(m)) return false; }
    else if (cutoff && m.quelle !== "viz") { const d = parseDatum(m.datum); if (d && d.getTime() < cutoff) return false; }
    if (q && !(m.titel + " " + (m.text || "") + " " + (m.ort || "")).toLowerCase().includes(q)) return false;
    if (state.idFilter && !state.idFilter.has(m.id)) return false;
    return !state.onlyApprox || (m.lat == null && sammelOrt(m) === state.onlyApprox);
  });
}
const visible = () => base().filter((m) => state.cat === "all" || m.kategorie === state.cat);

/* ---------------------------------------------------------------- Rendern */
function renderAll() {
  if (state.nurNeu && !ortMeldungen().some(istNeu)) neuAus();
  if (state.selected && !visible().some((m) => m.id === state.selected)) { state.selected = null; kartenStandZurueck(); } // passt nicht mehr zum Filter
  renderFilterHinweis(); renderOrtButtons(); renderStand(); renderTermineButton(); renderChips(); renderList(); renderMap(); renderDetail(); renderSources();
}

function renderOrtButtons() {
  for (const id of Object.keys(ORTE)) $("ort-" + id).setAttribute("aria-pressed", String(state.orte.includes(id)));
}

/* Alle gedrückt = alles, sonst nur die eingeschalteten Orte. Der Speichername trägt eine 2, damit Glienicke bei allen einmal eingeschaltet startet. Der letzte aktive bleibt an, sonst wäre die Seite leer. */
function toggleOrt(id) {
  const an = state.orte.includes(id);
  if (an && state.orte.length === 1) { kurzHinweis("Ein Ort muss an bleiben"); return; }
  state.orte = Object.keys(ORTE).filter((o) => (o === id ? !an : state.orte.includes(o)));
  try { localStorage.setItem("frohnau-radar-orte-2", state.orte.join(",")); } catch (e) { /* Speicher gesperrt: gilt nur bis zum Neuladen */ }
  ohneSonderFilter(); state.selected = null; state.kartenStand = null;
  renderAll();
  zeigeOrte();
  if (state.view === "sbahn") { $("sbahn").replaceChildren(h("div", { class: "empty" }, "Lade Abfahrten …")); loadSbahn(); }
}

/* Karte auf die eingeschalteten Ortsteile ausrichten (geht nur, wenn die Karte gerade sichtbar ist). */
function zeigeOrte() {
  if (!map) return;
  if (!$("map").offsetWidth) { state.neuAusrichten = true; return; }
  state.neuAusrichten = false;
  map.invalidateSize();
  map.fitBounds(state.orte.flatMap((o) => ORTE[o].bounds));
}

function renderStand() {
  const n = ortMeldungen().length;
  const t = state.lauf || (state.status && state.status.letzter_lauf);
  $("stand").textContent = t ? "geprüft " + ago(t) + " · " + n + " Meldungen" : n + " Meldungen";
  const neu = base().filter(istNeu).length;
  $("neu").hidden = !neu && !state.nurNeu;
  $("neu").textContent = "✨ " + neu + " neu";
}

function renderTermineButton() {
  const n = ortMeldungen().filter(terminInZeitraum).length;
  const b = $("termine");
  b.setAttribute("aria-pressed", String(state.termine));
  b.textContent = "📅 Termine" + (n ? " (" + n + ")" : "");
}

function renderChips() {
  const items = base();
  const box = $("chips");
  box.replaceChildren(...CATS.map((c) => {
    const n = c.id === "all" ? items.length : items.filter((m) => m.kategorie === c.id).length;
    return h("button", { class: "chip", style: "--c:" + c.color, "aria-pressed": String(state.cat === c.id), onclick: () => { state.cat = c.id; if (state.vorNeu) state.vorNeu.cat = c.id; ohneSonderFilter(); selectItem(null); renderAll(); } },
      c.icon + " " + c.label, h("span", { class: "n" }, n));
  }));
}

function renderList() {
  const items = visible();
  if (state.termine) items.sort((a, b) => (nextTermin(a) + (a.termin_zeit || "")).localeCompare(nextTermin(b) + (b.termin_zeit || "")));
  $("count").textContent = "(" + items.length + ")";
  const box = $("list");
  box.replaceChildren();
  if (state.onlyApprox || state.idFilter) {
    box.append(h("div", { class: "banner" },
      h("span", null, sonderFilter()),
      h("button", { onclick: () => { ohneSonderFilter(); renderAll(); } }, "Alle zeigen")));
  }
  const hinweis = ["all", "verkehr"].includes(state.cat) && !state.termine && !state.idFilter && !state.onlyApprox && !state.q ? stoerungsHinweis() : null;
  if (hinweis) box.append(h("div", { class: "banner" }, h("span", null, hinweis)));
  const neu = base().filter(istNeu).length;
  if (neu && !state.termine && !state.idFilter && !state.onlyApprox) {
    box.append(h("div", { class: "banner neu" },
      h("span", null, "✨ " + (neu === 1 ? "1 neue Meldung" : neu + " neue Meldungen") + " seit deinem letzten Besuch" + (state.besuch.davor ? " (" + ago(new Date(state.besuch.davor).toISOString()) + ")" : "")),
      h("div", { class: "knoepfe" },
        h("button", { onclick: zeigeNeue }, state.nurNeu ? "Alle zeigen" : "Nur neue"),
        h("button", { onclick: allesGelesen }, "Gelesen"))));
  }
  if (!items.length) {
    const total = ortMeldungen().length;
    box.append(h("div", { class: "empty" }, total
      ? (state.termine ? (state.days === 1 ? "Heute keine Termine." : "Keine kommenden Termine gefunden.") : state.days === 1 ? "Heute noch keine Meldungen für diese Filter. Oben einen längeren Zeitraum wählen, um ältere zu sehen." : "Keine Meldungen für diese Filter.")
      : "Noch keine Meldungen. Der Collector läuft regelmäßig; sobald er Treffer für " + ortsnamen(state.orte) + " findet, erscheinen sie hier."));
    return;
  }
  for (const m of items) {
    const c = catOf(m.kategorie);
    box.append(h("button", { class: "card", style: "--c:" + c.color, "aria-current": String(state.selected === m.id), onclick: () => selectItem(m.id, { fly: true, toMap: true }) },
      h("div", { class: "meta" }, h("span", { class: "cat" }, c.icon + " " + c.label), h("span", null, istNeu(m) ? h("b", { class: "neumarke" }, "NEU") : null, rel(m.datum))),
      terminLine(m) ? h("div", { class: "termin" }, terminLine(m)) : null,
      bauZeile(m) ? h("div", { class: "termin" }, bauZeile(m)) : null,
      h("h3", null, m.titel),
      m.text ? h("p", null, m.text.length > 150 ? m.text.slice(0, 150).trimEnd() + " …" : m.text) : null,
      h("div", { class: "ort" }, ortZeile(m))));
  }
}

function initMap() {
  if (!window.L) { $("maperror").hidden = false; return; }
  map = L.map("map", { zoomControl: true });
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>-Mitwirkende',
  }).addTo(map);
  map.fitBounds(state.orte.flatMap((o) => ORTE[o].bounds));
  layer = L.layerGroup().addTo(map);
  orteLayer = { apo: L.layerGroup(), lade: L.layerGroup(), halt: L.layerGroup() };
  map.on("click", () => selectItem(null));
  map.on("dragstart", () => { state.kartenStand = null; }); // selbst verschoben: Ausschnitt behalten
  map.on("zoomend", () => renderMap());
}

function esc2(t) { return String(t == null ? "" : t).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

/* Feste Orte (Apotheken, Ladesäulen) als eigene Ebenen, unabhängig von den Meldungen. */
/* Ortsangabe in der Notdienstsuche von aponet.de */
const notdienstOrt = (id) => { const o = ORTE[id] || ORTE.frohnau; return o.notdienst || o.plz + "-Berlin"; };
/* Notdienst-Suche der Apothekerkammer Berlin im Fenster. Den Rahmen stellt die Kammer ausdrücklich zum Einbinden bereit
   (Bezirk 13 = Reinickendorf). Geladen wird er erst beim Öffnen, vorher geht keine Anfrage an die Kammer. */
const NOTDIENST_URL = "https://www.akberlin.de/notdienst.html?type=2546856&tx_akbnotdienst_notdienst[bezirk]=13";
function zeigeNotdienst(ort) {
  $("ndaponet").href = "https://www.aponet.de/notdienstsuche/" + notdienstOrt(ort);
  $("ndrahmen").replaceChildren(h("iframe", { src: NOTDIENST_URL, title: "Notdienst-Suche der Apothekerkammer Berlin" }));
  $("notdienst").showModal();
}
function ortePopup(kind, a) {
  const hier = orteVon(a);
  const notdienst = "https://www.aponet.de/notdienstsuche/" + notdienstOrt(hier[0]);
  const link = (u, t) => (/^https?:/.test(u || "") ? '<br><a href="' + esc2(u) + '" target="_blank" rel="noopener">' + t + "</a>" : "");
  if (kind === "apo") {
    const tel = a.tel ? '<br>Tel. <a href="tel:' + esc2(a.tel.replace(/\s/g, "")) + '">' + esc2(a.tel) + "</a>" : "";
    return "<b>" + esc2(a.name) + "</b>" + (a.adresse ? "<br>" + esc2(a.adresse) + ", " + esc2(ortsnamen(hier)) : "") + "<br>" + esc2(a.zeiten || "Öffnungszeiten nicht hinterlegt") + tel +
      link(a.web, "Webseite") + (hier.some((o) => BERLIN.includes(o)) ? '<br><a href="' + esc2(notdienst) + '" data-notdienst="' + esc2(hier[0]) + '">Wer hat jetzt Notdienst?</a>' : link(notdienst, "Wer hat jetzt Notdienst? (aponet)"));
  }
  return "<b>Ladesäule · " + esc2(a.anbieter) + "</b>" + (a.adresse ? "<br>" + esc2(a.adresse) : "") + "<br>" +
    (a.punkte === null ? "Zahl der Ladepunkte nicht hinterlegt" : (a.punkte || 1) + " Ladepunkt" + ((a.punkte || 1) > 1 ? "e" : "")) +
    (a.leistung ? ", " + esc2(a.leistung) : "") + (a.zeiten ? "<br>" + esc2(a.zeiten) : "") + (a.hinweis ? "<br>" + esc2(a.hinweis) : "") +
    "<br>Preis: " + esc2(a.preis || "beim Anbieter erfragen") + link(a.web, "Anbieter");
}

function renderOrte() {
  if (!map || !orteLayer) return;
  const defs = [["apo", "apotheken", "💊", "zeigeApo"], ["lade", "laden", "🔌", "zeigeLade"]];
  for (const [kind, key, icon, flag] of defs) {
    const lg = orteLayer[kind];
    const hier = festeOrteHier(key);
    const hatOrte = hier.length > 0;
    const on = !!state[flag] && hatOrte;
    const b = $(kind);
    if (b) { b.setAttribute("aria-pressed", on ? "true" : "false"); b.disabled = !hatOrte; }
    const stand = on ? JSON.stringify(hier) : ""; // nur bei Änderung neu zeichnen, sonst ginge ein offenes Fenster beim Zoomen zu
    if (stand === (lg.stand || "")) continue;
    lg.stand = stand;
    lg.clearLayers();
    if (!on) { map.removeLayer(lg); continue; }
    for (const a of hier) {
      L.marker([a.lat, a.lng], { zIndexOffset: -100, icon: L.divIcon({ className: "", iconSize: [26, 26], iconAnchor: [13, 13],
        html: '<div class="pin ' + kind + '" style="width:26px;height:26px">' + icon + "</div>" }) })
        .bindPopup(ortePopup(kind, a)).addTo(lg);
    }
    lg.addTo(map);
  }
}

/* Haltestellen: eigene Ebene, die nur bei einer Änderung neu entsteht, sonst ginge ein offenes Abfahrtsfenster beim Neuladen der Daten zu. */
const HALT_ZOOM = 15; // weiter weg nur Punkte statt Symbole
const haltState = { gezeichnet: null, timer: null, offen: null };
function renderHaltestellen() {
  if (!map || !orteLayer) return;
  $("map").classList.toggle("fern", map.getZoom() < HALT_ZOOM);
  const hier = (state.haltestellen || []).filter(imOrt);
  const on = !!state.zeigeHalt && hier.length > 0;
  const b = $("halt");
  b.disabled = !hier.length;
  b.setAttribute("aria-pressed", String(on));
  const stand = on ? hier.map((s) => s.id + s.lat + s.lng + s.name).join() : "";
  if (stand === haltState.gezeichnet) return;
  haltState.gezeichnet = stand;
  orteLayer.halt.clearLayers();
  if (!on) { map.removeLayer(orteLayer.halt); return; }
  for (const s of hier) {
    const box = h("div", { class: "abfahrten" });
    L.marker([s.lat, s.lng], { zIndexOffset: s.bahn ? -150 : -200, title: s.name, alt: "Haltestelle " + s.name, icon: L.divIcon({ className: "", iconSize: [26, 26], iconAnchor: [13, 13],
      html: '<div class="halt' + (s.bahn ? " bahn" : "") + '">' + (s.bahn ? "S" : "H") + "</div>" }) })
      .bindPopup(box, { className: "haltpopup", minWidth: 250, maxWidth: 290 })
      .on("popupopen", (e) => { haltState.offen = s.id; if (state.selected) { state.kartenStand = null; selectItem(null); } zeigeAbfahrten(s, box, e.popup, true); })
      .on("popupclose", () => { if (haltState.offen === s.id) { haltState.offen = null; clearTimeout(haltState.timer); } })
      .addTo(orteLayer.halt);
  }
  orteLayer.halt.addTo(map);
}

/* Abfahrten erst beim Antippen holen, danach alle 30 Sekunden, solange das Fenster offen ist. */
async function zeigeAbfahrten(s, box, popup, neu) {
  clearTimeout(haltState.timer);
  const kopf = [h("b", { class: "hname" }, s.name), s.linien && s.linien.length ? h("div", { class: "hlinien" }, "Linien " + s.linien.join(", ")) : null];
  const fuellen = (...rest) => { box.replaceChildren(...kopf.filter(Boolean), ...rest); popup.update(); };
  if (neu) fuellen(h("div", { class: "hinfo" }, "Lade Abfahrten …"));
  if (neu || !document.hidden) {
    const erg = await holeAbfahrten(s.id);
    if (haltState.offen !== s.id) return; // inzwischen geschlossen oder andere Haltestelle geöffnet
    if (erg.fehler) fuellen(h("div", { class: "hinfo" }, "Die Abfahrten konnten gerade nicht geladen werden. Neuer Versuch in 30 Sekunden."));
    else {
      const deps = kommende(erg.list).slice(0, 7);
      fuellen(...(deps.length ? deps.map(depRow) : [h("div", { class: "hinfo" }, "Keine Abfahrten in den nächsten 90 Minuten.")]),
        h("div", { class: "hinfo" }, "Stand " + fmtClock(new Date().toISOString()) + " Uhr · VBB, ohne Gewähr"));
    }
  }
  clearTimeout(haltState.timer);
  haltState.timer = setTimeout(() => { if (haltState.offen === s.id) zeigeAbfahrten(s, box, popup, false); }, 30000);
}

function pinIcon(m, selected) {
  const c = catOf(m.kategorie), s = selected ? 32 : 24;
  return L.divIcon({ className: "", iconSize: [s, s], iconAnchor: [s / 2, s / 2],
    html: '<div class="pin' + (selected ? " sel" : "") + '" style="--c:' + c.color + ";width:" + s + "px;height:" + s + 'px">' + c.icon + (istNeu(m) ? '<i class="neupunkt"></i>' : "") + (nextTermin(m) ? '<i class="cal">📅</i>' : "") + "</div>" });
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
  renderOrte();
  renderHaltestellen();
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
  for (const ort of state.orte) {
    const vague = items.filter((x) => x.lat == null && sammelOrt(x) === ort);
    if (!vague.length) continue;
    L.marker(ORTE[ort].center, { zIndexOffset: -500, icon: L.divIcon({ className: "", iconSize: [34, 34], iconAnchor: [17, 17],
      html: '<div class="pin vague" style="width:34px;height:34px">' + (vague.some(istNeu) ? '<i class="neupunkt"></i>' : "") + vague.length + "</div>" }), keyboard: false })
      .on("click", (e) => { L.DomEvent.stopPropagation(e); state.onlyApprox = ort; setView("liste"); renderAll(); })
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
    html: '<div class="pin cluster" style="--c:' + color + ';width:38px;height:38px">' + (list.some(istNeu) ? '<i class="neupunkt"></i>' : "") + list.length + "</div>" }) })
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
  const m = ortMeldungen().find((x) => x.id === state.selected);
  if (!m) { box.hidden = true; return; }
  const c = catOf(m.kategorie);
  box.style.setProperty("--c", c.color);
  box.replaceChildren(
    h("button", { class: "close", "aria-label": "Schließen", onclick: () => selectItem(null) }, "×"),
    h("div", { class: "meta" }, h("span", { class: "cat" }, c.icon + " " + c.label), " · " + rel(m.datum)),
    terminLine(m) ? h("div", { class: "termin" }, terminLine(m)) : null,
    bauZeile(m) ? h("div", { class: "termin" }, bauZeile(m)) : null,
    h("h2", null, m.titel),
    m.text ? h("p", null, m.text) : null,
    h("div", { class: "facts" },
      h("span", null, ortZeile(m)),
      h("span", null, "Quelle: " + m.quelle_name),
      m.gueltig_bis && !laeuft(m) ? h("span", null, "gültig bis " + fmtDate(m.gueltig_bis)) : null),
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
      st === "ok" ? h("div", { class: "info" }, (s.gefunden ?? 0) + " gefunden · " + (s.relevant ?? 0) + " mit Bezug zu " + ortsnamen(s.orte || ["frohnau"]) + " · zuletzt ok " + ago(s.zuletzt_ok)) : null,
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
/* Kartenausschnitt von vor dem Öffnen einer Meldung wiederherstellen */
function kartenStandZurueck() {
  const s = state.kartenStand;
  state.kartenStand = null;
  if (!map || !s) return;
  if (state.neuAusrichten) zeigeOrte();
  else map.setView(s.mitte, s.zoom, { animate: false });
}
/* Apotheken, Ladesäulen und Haltestellen gibt es nur auf der Karte: beim Einschalten dorthin wechseln, falls sie nicht zu sehen ist. */
function schalteEbene(flag, zeichne) {
  state[flag] = !state[flag];
  if (state[flag] && !$("map").offsetWidth) setView("karte");
  zeichne();
}
function selectItem(id, opts) {
  opts = opts || {};
  if (!id) kartenStandZurueck();
  state.selected = id;
  const m = id && (state.data.meldungen || []).find((x) => x.id === id);
  if (opts.toMap) setView("karte");
  renderList(); renderMap(); renderDetail();
  if (m && opts.fly && map && m.lat != null) {
    if (!state.kartenStand) state.kartenStand = { mitte: map.getCenter(), zoom: map.getZoom() };
    setTimeout(() => { if (state.selected !== id) return; map.invalidateSize(); map.flyTo([m.lat, m.lng], Math.max(map.getZoom(), 16), { duration: 0.8 }); }, 60);
  }
}

function setView(v) {
  state.view = v;
  document.body.dataset.view = v;
  const tab = v === "quellen" ? "quellen" : v === "sbahn" ? "sbahn" : "liste";
  $("list").hidden = tab !== "liste";
  $("sources").hidden = tab !== "quellen";
  $("sbahn").hidden = tab !== "sbahn";
  if (tab === "sbahn") loadSbahn();
  document.querySelectorAll(".tabbar button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
  document.querySelectorAll(".ptabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
  if (v === "karte" && map) setTimeout(() => { map.invalidateSize(); if (state.neuAusrichten && !state.selected) zeigeOrte(); }, 50);
}

/* ---------------------------------------------------------------- S-Bahn und Bus
   Live-Abfahrten direkt aus dem Browser über die öffentliche VBB-Schnittstelle (transport.rest, ohne Schlüssel).
   Die Haltestellen-IDs stehen oben in ORTE; gezeigt werden die eingeschalteten Ortsteile. Fällt die Schnittstelle aus, steht hier ein Hinweis mit Links. */
const SBAHN_PATH = "/departures?duration=90&results=40&subway=false&tram=false&ferry=false&express=false&regional=false&language=de";
// Der öffentliche VBB-Dienst fällt gelegentlich aus; dann wird der BVG-Dienst (gleiche Haltestellennummer) versucht.
const SBAHN_APIS = ["https://v6.vbb.transport.rest", "https://v6.bvg.transport.rest"];
const sbahnState = { timer: null, lauf: 0 };

function fmtClock(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Berlin" });
}

function depRow(d) {
  const when = d.when || d.plannedWhen;
  const mins = Math.round((new Date(when) - Date.now()) / 60000);
  const delay = typeof d.delay === "number" ? Math.round(d.delay / 60) : 0;
  const name = (d.line && d.line.name) || "S";
  const rest = d.cancelled ? h("small", { class: "cxl" }, "fällt aus")
    : h("small", { class: delay >= 2 ? "late" : "ontime" }, (mins <= 0 ? "jetzt" : "in " + mins + " Min.") + (delay >= 2 ? " · +" + delay : ""));
  return h("div", { class: "dep" + (d.cancelled ? " cx" : "") },
    h("span", { class: "ln" + (/85/.test(name) ? " s85" : "") }, name),
    h("span", { class: "to" }, (d.direction || "").replace(/\s*\(Berlin\)$/, ""), d.platform ? " · Gl. " + d.platform : ""),
    h("span", { class: "tm" }, h("b", null, fmtClock(when)), rest));
}

/* Service-Links: nur Direktlinks, die geprüft wurden. Termine und Störungen liegen bei den jeweiligen Stellen
   (adressgenau oder ohne offene Schnittstelle), deshalb hier keine eigenen Daten. */
const BERLIN = ["frohnau", "hermsdorf"];
const SERVICE_BLOCKS = [
  { title: "💊 Apotheken-Notdienst", knopf: true, hint: "Der Notdienst wechselt täglich, oft ist eine Apotheke in einem Nachbarort dran.", links: [
    ["Nächste Notdienst-Apotheke ab Frohnau", "https://www.aponet.de/notdienstsuche/13465-Berlin", "aponet.de, nach Entfernung sortiert, mit Umland", "frohnau"],
    ["Nächste Notdienst-Apotheke ab Hermsdorf", "https://www.aponet.de/notdienstsuche/13467-Berlin", "aponet.de, nach Entfernung sortiert, mit Umland", "hermsdorf"],
    ["Nächste Notdienst-Apotheke ab Glienicke", "https://www.aponet.de/notdienstsuche/16548-Glienicke", "aponet.de, nach Entfernung sortiert, Berlin und Brandenburg", "glienicke"],
  ]},
  { title: "🗑 Müll & Sperrmüll", ort: BERLIN, hint: "Die Abfuhrtermine hängen an deiner Adresse und stehen nur im Kalender der Berliner Stadtreinigung. Sperrmüll nur über die offizielle BSR-Seite buchen: Die BSR warnt vor unseriösen Anbietern, die sich als BSR ausgeben.", links: [
    ["Abfuhrkalender – wann wird meine Tonne geleert?", "https://www.bsr.de/abfuhrkalender", "Adressgenau für Restmüll, Biogut und Wertstoffe"],
    ["Sperrmüll-Abholung buchen", "https://www.bsr.de/sperrmuell-buchen", "Nur über bsr.de oder Telefon 030 7592-4900"],
    ["BSR-Kieztage – Sperrmüll im Kiez abgeben", "https://www.bsr.de/meinkieztag", "Termine nach Bezirk, Reinickendorf auswählen"],
    ["BSR-App", "https://www.bsr.de/bsr-app", "Abfuhrkalender mit Erinnerung, Recyclinghöfe, Abfall-ABC"],
    ["Feiertagsregelung: Weihnachten und Neujahr", "https://www.bsr.de/presse/weihnachten-neujahr-2026-bsr-verschiebt-muellabfuhrtermine", "Geänderte Abfuhrtermine zum Jahreswechsel"],
    ["Ordnungsamt Reinickendorf – Aktuelles", "https://www.berlin.de/ba-reinickendorf/politik-und-verwaltung/aemter/ordnungsamt/aktuelles/", "u. a. Hinweise zu BSR-Kieztagen im Bezirk"],
  ]},
  { title: "🗑 Müll & Sperrmüll in Glienicke", ort: "glienicke", hint: "Zuständig ist die AWU Oberhavel, nicht die Berliner Stadtreinigung.", links: [
    ["Abfuhrkalender", "https://www.awu-oberhavel.de/fuer-haushalte/zusatzinfos/abfallkalender", "AWU Oberhavel"],
    ["Tourenplan", "https://www.awu-oberhavel.de/fuer-haushalte/zusatzinfos/tourenplan", "Welche Straße gehört zu welcher Tour?"],
    ["Sperrmüll anmelden", "https://www.awu-oberhavel.de/fuer-haushalte/entsorgung/sperrmuell-anmeldung", "AWU Oberhavel"],
  ]},
  { title: "⚡ Störungen & Warnungen", hint: "Bei Gefahr für Leib und Leben: 112. Einen Stromausfall bitte nicht über 110 oder 112 melden, sondern beim Netzbetreiber.", links: [
    ["Stromausfall in Glienicke – E.DIS Netz", "https://www.e-dis-netz.de/", "Störungsnummer 03361 7332333, rund um die Uhr", "glienicke"],
    ["Baustellen auf Landesstraßen und der B96", "https://geoportal.brandenburg.de/de/cms/portal/start/map/7408", "Karte für ganz Brandenburg, täglich aktualisiert", "glienicke"],
    ["Schäden melden: Maerker Glienicke/Nordbahn", "https://maerker.brandenburg.de/bb/glienicke-nordbahn", "Schlaglöcher, Müll, defekte Laternen", "glienicke"],
    ["Notdienste und wichtige Nummern der Gemeinde", "https://www.glienicke.eu/mein-glienicke/was-erledige-ich-wo-/wichtige-telefonnummern-und-notdienste/", "u. a. Wasser, Gas, Bereitschaftsdienste", "glienicke"],
    ["BVG: aktuelle Störungen und Umleitungen", "https://www.bvg.de/de/verbindungen/stoerungsmeldungen", "Bus 125 und 220, Baustellen und Umleitungen", BERLIN],
    ["S-Bahn Berlin: Störungen und Bauarbeiten", "https://sbahn.berlin/fahren/fahrplan/fahrplanaenderungen/", "Linien S1 und S85 ab S Frohnau", BERLIN],
    ["Stromausfall – Störungsmanagement Stromnetz Berlin", "https://www.stromnetz.berlin/fur-berlin/leichte-sprache/stoerungsmanagement-ls/", "Telefon 0800 211 25 25, kostenlos, rund um die Uhr", BERLIN],
    ["Defekte Straßenlaterne melden", "https://www.stromnetz.berlin/en/lighting/operation-lighting-systems/", "Störungsnummer öffentliche Beleuchtung 0800 110 2010", BERLIN],
    ["Wasser: Störung oder Rohrbruch melden", "https://www.bwb.de/de/kundenservice.php", "Berliner Wasserbetriebe, Entstörungsdienst 0800 292 75 87", BERLIN],
    ["Warnung der Bevölkerung (NINA, KATWARN)", "https://www.berlin.de/katastrophenschutz/warnung-und-information/warnung-und-information-der-bevoelkerung/warnung-und-information-der-bevoelkerung-in-gefahrenlagen-1273411.php", "Amtliche Warn-Apps für Berlin", BERLIN],
  ]},
  { title: "🏛 Rathaus Glienicke/Nordbahn", ort: "glienicke", links: [
    ["Öffnungszeiten des Rathauses", "https://www.glienicke.eu/mein-glienicke/oeffnungszeiten/", "Hauptstraße 19"],
    ["Bürgerservice", "https://www.glienicke.eu/rathaus-politik/buergerservice/", "Dienstleistungen, Formulare, Termine"],
    ["Ratsinformationssystem", "https://www.ratsinfo-online.de/glienicke-bi/", "Sitzungen und Beschlüsse der Gemeindevertretung"],
    ["Veranstaltungskalender", "https://www.glienicke.eu/freizeit-kultur/veranstaltungskalender/", "Kultur, Sport, Vereine"],
  ]},
  { title: "🏛 Bürger & Politik", ort: BERLIN, links: [
    ["Bürgeramt Rathaus Reinickendorf", "https://service.berlin.de/standort/122304/", "Termin nötig, Telefon 115"],
    ["Bezirksverordnetenversammlung (BVV)", "https://www.berlin.de/ba-reinickendorf/politik-und-verwaltung/bezirksverordnetenversammlung/", "Sitzungen, Livestream, Beschlüsse"],
    ["Bürgerinformationssystem der BVV", "https://service.berlin.de/buegerinformationssystem-bvv/", "Tagesordnungen und Drucksachen"],
    ["Beschlüsse des Bezirksamtes", "https://www.berlin.de/ba-reinickendorf/politik-und-verwaltung/bezirksamt/beschluesse-des-bezirksamtes/", "Bezirksamt Reinickendorf"],
  ]},
  { title: "🎭 Kultur in Frohnau", ort: "frohnau", links: [
    ["Kulturhaus Centre Bagatelle – Veranstaltungen", "https://www.centre-bagatelle.de/veranstaltungen/", "Konzerte, Ausstellungen, Diskurse"],
  ]},
];

/* Ohne Ortsangabe gilt ein Eintrag überall, sonst nur bei einem eingeschalteten dieser Orte. */
const hatOrt = (o) => !o || [].concat(o).some((x) => state.orte.includes(x));

function linkList(links) {
  return h("ul", { class: "links" }, links.filter((l) => hatOrt(l[3])).map(([t, u, s]) => h("li", null,
    h("a", { href: u, target: "_blank", rel: "noopener noreferrer" }, h("span", null, t, h("small", { style: "display:block;color:var(--faint);font-size:12px" }, s))))));
}

function serviceBlocks() {
  return SERVICE_BLOCKS.filter((b) => hatOrt(b.ort)).flatMap((b) => [
    h("div", { class: "sec", style: "margin-top:26px" }, b.title),
    ...(b.knopf && hatOrt(BERLIN) ? [h("button", { class: "ndknopf", type: "button", "data-notdienst": state.orte.find((o) => BERLIN.includes(o)) }, "Wer hat jetzt Notdienst in Reinickendorf?")] : []),
    linkList(b.links),
    ...(b.hint ? [h("p", { class: "hint" }, b.hint)] : []),
  ]);
}

/* Abfahrten eines Bahnhofs. erg: { list } oder { fehler } */
/* Abfahrten, die noch nicht vorbei sind (eine Minute Spielraum) */
const kommende = (list) => list.filter((d) => new Date(d.when || d.plannedWhen).getTime() >= Date.now() - 60000);

function bahnhofBlock(id, erg) {
  const ort = ORTE[id];
  const out = [h("div", { class: "sec" }, ort.bus ? "🚌 Nächste Busse ab " + ort.bus : "🚆 Nächste S-Bahn ab S " + ort.name)];
  if (erg.fehler) {
    out.push(h("div", { class: "empty" }, "Die Abfahrten konnten gerade nicht geladen werden. Bitte später erneut versuchen.",
      h("div", { class: "hint", style: "margin-top:8px" }, "Technische Angabe: " + erg.fehler)));
  } else {
    const deps = kommende(erg.list);
    const buses = deps.filter((d) => d.line && d.line.product === "bus");
    const trains = deps.filter((d) => !buses.includes(d));
    const north = trains.filter((d) => /frohnau|oranienburg|hennigsdorf|borgsdorf|birkenwerder|hohen neuendorf|schildow|mühlenbeck/i.test(d.direction || ""));
    const south = trains.filter((d) => !north.includes(d));
    const group = (title, items) => items.length ? [h("div", { class: "info", style: "margin:14px 0 2px" }, title), ...items.slice(0, 5).map(depRow)] : [];
    out.push(...group(ort.nord, north), ...group("Richtung Wannsee / Berlin-Mitte", south));
    if (ort.bus) out.push(...buses.slice(0, 10).map(depRow));
    else if (buses.length) out.push(h("div", { class: "sec", style: "margin-top:22px" }, "🚌 Bus ab S " + ort.name), ...buses.slice(0, 6).map(depRow));
    const notes = [];
    deps.forEach((d) => (d.remarks || []).forEach((r) => {
      const t = r && r.type === "warning" ? String(r.summary || r.text || "").trim() : "";
      if (t && !notes.includes(t)) notes.push(t);
    }));
    if (notes.length) out.push(h("div", { class: "sec", style: "margin-top:22px" }, "⚠ Hinweise zu Störungen"), ...notes.slice(0, 3).map((t) => h("p", { class: "hint" }, t.length > 220 ? t.slice(0, 217) + "…" : t)));
    if (!deps.length) out.push(h("div", { class: "empty" }, "Keine Abfahrten in der nächsten Zeit gefunden."));
  }
  out.push(h("ul", { class: "links", style: "margin-top:12px" }, ort.links.map(([t, u]) => h("li", null, h("a", { href: u, target: "_blank", rel: "noopener noreferrer" }, t)))));
  return h("section", { class: "bahnhof" }, out);
}

function renderSbahn(orte, ergebnisse) {
  $("sbahn").replaceChildren(
    ...orte.map((id, i) => bahnhofBlock(id, ergebnisse[i])),
    h("div", { class: "info" }, "Stand " + fmtClock(new Date().toISOString()) + " Uhr · aktualisiert sich alle 30 Sekunden"),
    h("p", { class: "hint" }, "Fahrplan- und Echtzeitdaten des VBB über die Community-Schnittstelle v6.vbb.transport.rest. Beim Öffnen dieser Ansicht fragt dein Browser diesen Dienst direkt ab. Ohne Gewähr; verbindlich sind Anzeigen am Bahnhof und die offiziellen Auskünfte."),
    ...serviceBlocks());
}

/* Holt die Abfahrten einer Haltestelle (VBB-Nummer), notfalls über den Ausweichdienst. Wirft nie. */
async function holeAbfahrten(stop) {
  const problems = [];
  for (const api of SBAHN_APIS) {
    const ctrl = new AbortController();
    const to = setTimeout(() => ctrl.abort(), 10000);
    try {
      const res = await fetch(api + "/stops/" + encodeURIComponent(stop) + SBAHN_PATH, { signal: ctrl.signal, cache: "no-store" });
      if (!res.ok) throw new Error("HTTP " + res.status);
      const j = await res.json();
      const list = Array.isArray(j) ? j : j.departures;
      if (!Array.isArray(list)) throw new Error("unerwartetes Format");
      return { list };
    } catch (e) {
      problems.push(api.split("/")[2] + ": " + (e.name === "AbortError" ? "Zeitüberschreitung" : (e.message === "Failed to fetch" ? "keine Verbindung oder blockiert" : e.message)));
    } finally { clearTimeout(to); }
  }
  console.error("Abfahrten " + stop + ":", problems);
  return { fehler: problems.join(" · ") };
}

async function loadSbahn() {
  clearTimeout(sbahnState.timer);
  if (state.view !== "sbahn") return;
  const lauf = ++sbahnState.lauf; // wird inzwischen umgeschaltet, verfällt das ältere Ergebnis
  const orte = [...state.orte];
  const ergebnisse = await Promise.all(orte.map((o) => holeAbfahrten(ORTE[o].stop)));
  if (lauf !== sbahnState.lauf) return;
  renderSbahn(orte, ergebnisse);
  sbahnState.timer = setTimeout(loadSbahn, 30000);
}

function init() {
  document.querySelectorAll(".tabbar button").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
  document.querySelectorAll(".ptabs button").forEach((b) => b.addEventListener("click", () => setView(b.dataset.tab)));
  $("search").addEventListener("input", (e) => { state.q = e.target.value; if (state.vorNeu) state.vorNeu.q = state.q; renderAll(); });
  // Gewählten Zeitraum merken (nur dieses Gerät, nur der Wert), damit er beim Neuladen erhalten bleibt
  try {
    const saved = localStorage.getItem("frohnau-radar-tage");
    if (saved !== null && [...$("days").options].some((o) => o.value === saved)) { $("days").value = saved; state.days = parseInt(saved, 10); }
  } catch (e) { /* Speicher gesperrt: Standardwert bleibt */ }
  try {
    const orte = (localStorage.getItem("frohnau-radar-orte-2") || "").split(",").filter((o) => ORTE[o]);
    if (orte.length) state.orte = orte;
  } catch (e) { /* Speicher gesperrt: alle Orte */ }
  for (const id of Object.keys(ORTE)) $("ort-" + id).addEventListener("click", () => toggleOrt(id));
  $("apo").addEventListener("click", () => schalteEbene("zeigeApo", renderOrte));
  $("lade").addEventListener("click", () => schalteEbene("zeigeLade", renderOrte));
  // Erfassungsphase, weil Leaflet Klicks in Kartenfenstern nicht weitergibt
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("[data-notdienst]");
    if (a) { e.preventDefault(); zeigeNotdienst(a.dataset.notdienst); }
  }, true);
  $("ndzu").addEventListener("click", () => $("notdienst").close());
  $("notdienst").addEventListener("click", (e) => { if (e.target === $("notdienst")) $("notdienst").close(); });
  $("notdienst").addEventListener("close", () => $("ndrahmen").replaceChildren());
  $("halt").addEventListener("click", () => schalteEbene("zeigeHalt", renderHaltestellen));
  $("neu").addEventListener("click", zeigeNeue);
  $("zurueck").addEventListener("click", zuruecksetzen);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load().catch(() => {}); }); // zurück auf der Seite: frisch laden
  $("termine").addEventListener("click", () => { const an = !state.termine; neuAus(); state.termine = an; ohneSonderFilter(); selectItem(null); renderAll(); });
  $("days").addEventListener("change", (e) => {
    state.days = parseInt(e.target.value, 10);
    ohneSonderFilter();
    try { localStorage.setItem("frohnau-radar-tage", e.target.value); } catch (err) { /* ignorieren */ }
    renderAll();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") selectItem(null); });
  state.data = { meldungen: [] };
  renderOrtButtons();
  initMap();
  setView("karte");
  load().catch((e) => { $("stand").textContent = "Daten nicht erreichbar"; console.error(e); });
  setInterval(() => load().catch(() => {}), REFRESH_MS);
}

init();
