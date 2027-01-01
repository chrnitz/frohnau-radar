"""Abruf der einzelnen Quellen. Jede Funktion liefert rohe Meldungen als Liste von Dicts:
{uid, titel, text, url, datum, lat?, lng?, ort?, gueltig_bis?}
"""
import json
import hashlib
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape as _unescape
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlparse

import geo
import netutil
import textutil
from textutil import html_to_text, mentions_frohnau, snippet

CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"
ATOM_NS = "{http://www.w3.org/2005/Atom}"

DATE_DMY = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
FOOTER_RE = re.compile(
    r"^(Zurück|Zur Übersicht|Weitere Meldungen|Seite drucken|Teilen|Kontakt|Impressum|"
    r"Datenschutz|Barrierefreiheit|Hinweisportal|Sitemap)\b", re.IGNORECASE)


class Context:
    """Gemeinsamer Zustand eines Laufs."""

    def __init__(self, config, seen, http_text=None, http_json=None, now=None):
        self.config = config
        self.ua = config["user_agent"]
        self.seen = seen                      # url -> {"relevant": bool, "t": iso}
        self.max_new = config.get("max_new_articles_per_run", 25)
        self.fetched_articles = 0
        self.keywords = list(config["frohnau"]["keywords"]) + list(config["frohnau"].get("street_keywords", []))
        # Ändern sich die Schlüsselwörter, werden früher aussortierte Artikel erneut geprüft.
        self.kw_hash = hashlib.sha1(("v2|" + "|".join(sorted(self.keywords))).encode("utf-8")).hexdigest()[:8]
        self.bbox = config["frohnau"]["bbox"]
        self.now = now or datetime.now(timezone.utc)
        self.haltestellen = None              # Haltestellen für die Karte, falls in diesem Lauf geholt
        self.feste_orte = None                # Apotheken und Ladesäulen, falls in diesem Lauf geholt
        self.http_text = http_text or (lambda url: netutil.get_text(url, self.ua))
        self.http_json = http_json or (lambda url: netutil.get_json(url, self.ua))

    def source_orte(self, source):
        return source.get("orte") or ["frohnau"]

    def match(self, text, source):
        """Welche Ortsteile der Quelle nennt der Text? -> Liste, leer = kein Bezug"""
        if self.source_orte(source) == ["frohnau"]:
            return ["frohnau"] if mentions_frohnau(text, self.keywords) else []
        return [o for o in self.source_orte(source) if textutil.ort_erwaehnt(text, self.config[o])]

    def kw_for(self, source):
        """Stand der Schlüsselwörter dieser Quelle. Reine Frohnau-Quellen behalten ihren alten Stand."""
        orte = self.source_orte(source)
        if orte == ["frohnau"]:
            return self.kw_hash
        teile = [self.kw_hash]
        for o in orte:
            c = self.config[o]
            teile += [o] + sorted(list(c["keywords"]) + c.get("street_keywords", []) + ["-" + x for x in c.get("ignorieren", [])])
        return hashlib.sha1("|".join(teile).encode("utf-8")).hexdigest()[:8]

    def is_known(self, url, source):
        """Schon geprüft? Bei Quellen für mehrere Ortsteile werden auch übernommene Artikel nach einer
        Änderung der Schlüsselwörter einmal neu gelesen, damit die Zuordnung zum Ortsteil stimmt."""
        known = self.seen.get(url)
        if not known:
            return False
        if known.get("kw") == self.kw_for(source):
            return True
        return bool(known.get("relevant")) and self.source_orte(source) == ["frohnau"]

    def now_iso(self):
        return self.now.strftime("%Y-%m-%dT%H:%M:%SZ")


def dmy_to_iso(text):
    m = DATE_DMY.search(text or "")
    if not m:
        return None
    day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return datetime(year, month, day).strftime("%Y-%m-%d")
    except ValueError:
        return None


# --------------------------------------------------------------------------- berlin.de
def parse_berlin_article(html_src):
    """Best-Effort-Parser für berlin.de-Meldungen (Polizei, Bezirksamt).

    Erwartet im Text eine Zeile 'Polizeimeldung vom TT.MM.JJJJ' (bzw. 'Pressemitteilung ... vom ...');
    die Zeile davor ist der Titel, danach folgen Bezirk, 'Nr.' und der Text.
    """
    text = html_to_text(html_src)
    lines = text.split("\n")
    title = date_iso = district = None
    body_start = 0
    date_line = re.compile(r"^(?:Polizeimeldung|Pressemitteilung|Meldung)\b[^\n]{0,40}?\bvom\s+(\d{1,2}\.\d{1,2}\.\d{4})\s*$", re.IGNORECASE)
    for i, line in enumerate(lines):
        m = date_line.match(line)
        if m and i > 0:
            k = i - 1
            while k > 0 and (not lines[k].strip() or re.match(r"^Direkt zur\b", lines[k])):
                k -= 1  # Sprunglinks wie 'Direkt zur Kontaktinformation' sind kein Titel
            title = lines[k]
            date_iso = dmy_to_iso(m.group(1))
            j = i + 1
            if j < len(lines) and len(lines[j]) < 50 and not re.match(r"^(Nr\.|Gemeinsame)", lines[j]):
                district = lines[j]
                j += 1
            while j < len(lines) and re.match(r"^(Nr\.\s*\d+|Gemeinsame Meldung\b.*|Erstmeldung\b.*)$", lines[j]):
                j += 1
            body_start = j
            break
    if not title:  # Rückfall: erste Überschrift + erstes Datum
        m = re.search(r"<h1[^>]*>(.*?)</h1>", html_src or "", re.IGNORECASE | re.DOTALL)
        if m:
            title = html_to_text(m.group(1)).replace("\n", " ").strip()
        date_iso = dmy_to_iso(text)
    if not title:
        return None
    body_lines = []
    for line in lines[body_start:body_start + 60]:
        if FOOTER_RE.match(line):
            break
        body_lines.append(line)
    body = "\n".join(body_lines)[:3500]
    return {"title": title, "date": date_iso, "district": district, "body": body}


def fetch_berlin_de(source, ctx):
    listing_url = source["listing_url"]
    pattern = re.compile(source["link_pattern"])
    urls = []
    if "{year}" in listing_url:  # Jahresliste: aktuelles und Vorjahr (für die ersten Monate eines Jahres)
        candidates = [listing_url.format(year=ctx.now.year - back) for back in (0, 1)]
    else:
        candidates = [listing_url]
    # Die Listen zeigen 50 Meldungen je Seite. Geblättert wird bis zum Ende des Aufbewahrungszeitraums.
    # War einmal alles geprüft (Merker), genügt es, bis zur ersten Seite ohne Neues zu lesen.
    page_param = source.get("page_param")
    merker = "vollstaendig:%s" % source.get("id", listing_url)
    schon_voll = (ctx.seen.get(merker) or {}).get("kw") == ctx.kw_for(source)
    grenze = (ctx.now - timedelta(days=ctx.config.get("retention_days", 120))).strftime("%Y-%m-%d")
    errors, seiten, komplett, fertig = [], 0, True, False
    for cand in candidates:
        if fertig:
            break
        for page_no in range(1, (int(source.get("max_pages", 8)) if page_param else 1) + 1):
            page_url = cand if page_no == 1 else "%s?%s=%d" % (cand, page_param, page_no)
            try:
                html_src = ctx.http_text(page_url)
            except netutil.FetchError as exc:
                komplett = False
                if page_no == 1:
                    errors.append(exc)
                break
            seiten += 1
            auf_seite = []
            for m in pattern.finditer(html_src):
                u = urljoin(cand, m.group(1))
                if u not in urls and u not in auf_seite:
                    auf_seite.append(u)
            urls.extend(auf_seite)
            if not page_param:
                continue
            if not auf_seite:
                break
            tage = ["%s-%s-%s" % (j, mo, t) for t, mo, j in re.findall(r"\b(\d{2})\.(\d{2})\.(\d{4})\s+\d{2}:\d{2}", html_src)]
            if (tage and min(tage) < grenze) or (schon_voll and all(ctx.is_known(u, source) for u in auf_seite)):
                fertig = True
                break
    if errors and len(errors) == len(candidates):
        raise errors[0]
    stats = {"seiten": seiten, "gefunden": len(urls), "geladen": 0, "relevant": 0, "nicht_lesbar": 0}
    items = []
    for url in urls[: source.get("max_links", 40)]:
        known = ctx.seen.get(url)
        if ctx.is_known(url, source):
            if known.get("relevant"):
                stats["relevant"] += 1  # schon früher übernommen: zählt für die Anzeige mit
            continue
        if ctx.fetched_articles >= ctx.max_new:
            komplett = False
            break
        ctx.fetched_articles += 1
        stats["geladen"] += 1
        try:
            page = ctx.http_text(url)
        except netutil.FetchError:
            komplett = False
            continue  # nicht als gesehen markieren, nächster Lauf versucht es erneut
        art = parse_berlin_article(page)
        if not art:
            stats["nicht_lesbar"] += 1
            ctx.seen[url] = {"relevant": False, "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
            continue
        orte = ctx.match(art["title"] + "\n" + art["body"], source)
        relevant = bool(orte)
        ctx.seen[url] = {"relevant": relevant, "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
        if not relevant:
            continue
        stats["relevant"] += 1
        items.append({
            "uid": url,
            "titel": art["title"],
            "text": art["body"],
            "url": url,
            "datum": art["date"] or ctx.now.strftime("%Y-%m-%d"),
            "bezirk": art["district"],
            "orte": orte,
        })
    if page_param and komplett:
        ctx.seen[merker] = {"relevant": False, "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
    return items, stats


# --------------------------------------------------------------------------- Straßenbauamt: Übersicht der Bauvorhaben
def parse_strassenbau(html_src, base_url):
    """Liest die Übersicht 'Straßenbaumaßnahmen im Bezirk'. Aufbau je Vorhaben: Bezeichnung, 'Ortsteil X',
    'Baubeginn: ...', 'Bauende: ...', Link. -> [{'titel','ortsteil','beginn','ende','url'}] (Zeiten als Text)"""
    marked = re.sub(r"<a\b[^>]*href=\"([^\"]*/artikel\.\d+\.php)\"[^>]*>", lambda m: "\n@@%s\n" % m.group(1), html_src or "", flags=re.IGNORECASE)
    marked = re.sub(r"(Baubeginn:|Bauende:)", r"\n\1", marked)
    out, cur, titel, aktiv = [], None, [], False
    for line in html_to_text(marked).split("\n"):
        if re.search(r"\b(?:Fax|Ansprechpartner)\b", line):  # Ende der Tabellenüberschrift
            aktiv, titel = True, []
        elif re.match(r"^Kontakt$", line):
            aktiv = False
        elif not aktiv:
            continue
        elif line.startswith("Ortsteil "):
            cur = {"titel": " ".join(titel), "ortsteil": line[9:].strip(), "beginn": "", "ende": "", "url": base_url}
            out.append(cur)
            titel = []
        elif cur is None or cur.get("zu"):
            if not re.match(r"^weitere Information", line, re.IGNORECASE):
                titel.append(line)
        elif line.startswith("Baubeginn:"):
            cur["beginn"] = line[10:].strip()
        elif line.startswith("Bauende:"):
            cur["ende"] = line[8:].strip()
        elif line.startswith("@@"):
            cur["url"], cur["zu"] = urljoin(base_url, line[2:]), True
    return [{k: v for k, v in e.items() if k != "zu"} for e in out if e["titel"]]


def fetch_strassenbau(source, ctx):
    eintraege = parse_strassenbau(ctx.http_text(source["listing_url"]), source["listing_url"])
    if not eintraege:
        raise netutil.FetchError("Übersicht enthält keine lesbaren Bauvorhaben (Seitenaufbau geändert?)")
    heute, items, beendet, eigene = ctx.now.date(), [], 0, 0
    for e in eintraege:
        orte = [o for o in ctx.source_orte(source) if ctx.config[o].get("name", o) in e["ortsteil"]]
        if not orte:
            continue
        eigene += 1
        ende = textutil.parse_zeitpunkt(e["ende"])
        if ende and ende < heute:  # Die Seite führt fertige Vorhaben weiter auf
            beendet += 1
            continue
        beginn = textutil.parse_zeitpunkt(e["beginn"], beginn=True)
        titel = re.split(r"\s+(?:von|zwischen|im Abschnitt|aktuell)\s+", e["titel"])[0]
        zeit = " · ".join(x for x in ("Baubeginn: " + e["beginn"] if e["beginn"] else "", "Bauende: " + e["ende"] if e["ende"] else "") if x)
        items.append({
            "uid": "strassenbau:" + e["url"] + ":" + titel, "titel": titel, "text": e["titel"] + ". " + zeit, "url": e["url"],
            "datum": beginn.isoformat() if beginn else ctx.now_iso(), "laeuft_bis": ende.isoformat() if ende else None,
            "termine": [], "orte": orte,
        })
    return items, {"gefunden": len(eintraege), "relevant": len(items), "vor_ort": eigene, "laut_plan_beendet": beendet}


# --------------------------------------------------------------------------- WordPress (Dorfzeitung)
def _to_utc_iso(value):
    if not value:
        return None
    value = str(value).strip()
    m = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{2}):(\d{2}))?$", value)
    if m:
        d, mo, y, h, mi = m.groups()
        value = "%s-%s-%sT%s:%s:00" % (y, mo, d, h or "00", mi or "00")
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        dt = None
    if dt is None:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_feed(xml_text):
    """RSS 2.0 und Atom -> [{'titel','url','datum','text'}]"""
    root = ET.fromstring(xml_text.strip())
    out = []
    for item in root.iter("item"):
        html_body = item.findtext(CONTENT_NS + "encoded") or item.findtext("description") or ""
        out.append({
            "titel": html_to_text(item.findtext("title") or "").replace("\n", " "),
            "url": (item.findtext("link") or "").strip(),
            "datum": _to_utc_iso(item.findtext("pubDate")),
            "text": html_to_text(html_body),
            "schlagworte": [(c.text or "").strip() for c in item.findall("category")],
        })
    for entry in root.iter(ATOM_NS + "entry"):
        link = entry.find(ATOM_NS + "link")
        body = entry.findtext(ATOM_NS + "content") or entry.findtext(ATOM_NS + "summary") or ""
        out.append({
            "titel": html_to_text(entry.findtext(ATOM_NS + "title") or "").replace("\n", " "),
            "url": (link.get("href") if link is not None else "") or "",
            "datum": _to_utc_iso(entry.findtext(ATOM_NS + "updated") or entry.findtext(ATOM_NS + "published")),
            "text": html_to_text(body),
        })
    return [e for e in out if e["titel"] and e["url"]]


def parse_wp_listing(html_src, base_url):
    """Fallback: Artikel-Links aus einer WordPress-Kategorie-Seite."""
    results = []
    for m in re.finditer(r"<h[2-4][^>]*>\s*<a[^>]+href=\"([^\"]+)\"[^>]*>(.*?)</a>", html_src or "", re.IGNORECASE | re.DOTALL):
        url = urljoin(base_url, m.group(1))
        title = html_to_text(m.group(2)).replace("\n", " ").strip()
        if title and url not in [r["url"] for r in results]:
            results.append({"url": url, "titel": title})
    return results


def _meta_date(page):
    m = re.search(r"property=\"article:published_time\"\s+content=\"([^\"]+)\"", page) or \
        re.search(r"content=\"([^\"]+)\"\s+property=\"article:published_time\"", page) or \
        re.search(r"<time[^>]+datetime=\"([^\"]+)\"", page)
    return _to_utc_iso(m.group(1)) if m else None


def _wp_body(page):
    """Artikeltext: bevorzugt der Inhaltsbereich (Avada: post-content), sonst <article>, sonst die ganze Seite."""
    i = page.find('class="post-content')
    if i >= 0:
        start = page.rfind("<", 0, i)
        depth, end = 0, min(len(page), start + 60000)
        for m in re.finditer(r"<(/?)div\b", page[start:end], re.IGNORECASE):
            depth += -1 if m.group(1) else 1
            if depth == 0:
                end = start + m.end()
                break
        return html_to_text(page[start:end])
    m = re.search(r"<article\b.*?</article>", page, re.IGNORECASE | re.DOTALL)
    return html_to_text(m.group(0) if m else page)


def ausgeblendet(entry, source):
    """Beiträge, die laut Konfiguration nicht erscheinen sollen: nach Titel (ausschliessen) oder Schlagwort (ohne_schlagworte)."""
    if source.get("ausschliessen") and re.search(source["ausschliessen"], entry["titel"], re.IGNORECASE):
        return True
    if "lorem ipsum" in entry.get("text", "").lower():  # Blindtext: Beitrag beim Herausgeber noch nicht fertig
        return True
    return bool(set(source.get("ohne_schlagworte", [])) & set(entry.get("schlagworte", [])))


def fetch_wordpress(source, ctx):
    stats = {"gefunden": 0, "geladen": 0, "relevant": 0, "quelle": "feed"}
    items = []
    entries = None
    if source.get("feed_url"):
        try:
            entries = parse_feed(ctx.http_text(source["feed_url"]))
        except (netutil.FetchError, ET.ParseError):
            entries = None
    if entries is not None:
        # Der Feed liefert meist nur 10 Einträge: weitere Seiten (?paged=2 ...) für den Zeitraum der letzten Monate
        for page_no in range(2, int(source.get("feed_pages", 1)) + 1):
            sep = "&" if "?" in source["feed_url"] else "?"
            try:
                more = parse_feed(ctx.http_text("%s%spaged=%d" % (source["feed_url"], sep, page_no)))
            except (netutil.FetchError, ET.ParseError):
                break
            if not more:
                break
            entries += [e for e in more if e["url"] not in [x["url"] for x in entries]]
        stats["gefunden"] = len(entries)
        for e in entries[: source.get("max_links", 15)]:
            if ausgeblendet(e, source):
                stats["ausgeblendet"] = stats.get("ausgeblendet", 0) + 1
                continue
            known = ctx.seen.get(e["url"])
            if ctx.is_known(e["url"], source):
                if known.get("relevant"):
                    stats["relevant"] += 1  # schon früher übernommen: zählt für die Anzeige mit
                continue
            if source.get("schlagwort"):  # nur Artikel, die die Redaktion selbst dem Ort zugeordnet hat
                orte = ctx.source_orte(source) if source["schlagwort"] in e.get("schlagworte", []) else []
            else:
                orte = ctx.match(e["titel"] + "\n" + e["text"], source)
            if source.get("require_keyword") and not orte:
                ctx.seen[e["url"]] = {"relevant": False, "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
                continue
            ctx.seen[e["url"]] = {"relevant": True, "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
            stats["relevant"] += 1
            items.append({"uid": e["url"], "titel": e["titel"], "text": e["text"], "url": e["url"],
                          "datum": e["datum"] or ctx.now_iso(), "orte": orte})
        return items, stats
    # Fallback HTML (auch für Such- und Kategorieseiten ohne Feed): ein oder mehrere Listenseiten
    stats["quelle"] = "html"
    listing = []
    errors = []
    list_urls = source.get("listing_urls") or [source["listing_url"]]
    for lurl in list_urls:
        try:
            for e in parse_wp_listing(ctx.http_text(lurl), lurl):
                if e["url"] not in [x["url"] for x in listing]:
                    listing.append(e)
        except netutil.FetchError as exc:
            errors.append(exc)
    if errors and len(errors) == len(list_urls):
        raise errors[0]
    stats["gefunden"] = len(listing)
    min_mentions = int(source.get("min_mentions", 1))
    for e in listing[: source.get("max_links", 15)]:
        known = ctx.seen.get(e["url"])
        if ctx.is_known(e["url"], source):
            if known.get("relevant"):
                stats["relevant"] += 1
            continue
        if ctx.fetched_articles >= ctx.max_new:
            break
        ctx.fetched_articles += 1
        stats["geladen"] += 1
        try:
            page = ctx.http_text(e["url"])
        except netutil.FetchError:
            continue
        body = _wp_body(page)
        orte = ctx.match(e["titel"] + "\n" + body, source)
        if source.get("require_keyword"):
            im_titel = ctx.match(e["titel"], source)
            orte = [o for o in orte if o in im_titel or min_mentions <= 1
                    or len(re.findall(ctx.config[o].get("name", o), body, re.IGNORECASE)) >= min_mentions]
            if not orte:
                ctx.seen[e["url"]] = {"relevant": False, "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
                continue
        ctx.seen[e["url"]] = {"relevant": True, "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
        stats["relevant"] += 1
        items.append({"uid": e["url"], "titel": e["titel"], "text": body, "url": e["url"],
                      "datum": _meta_date(page) or ctx.now_iso(), "orte": orte})
    return items, stats


# --------------------------------------------------------------------------- VIZ Baustellen
def _first_point(geometry):
    """Erster Koordinatenpunkt (lon, lat) einer beliebigen GeoJSON-Geometrie."""
    if not isinstance(geometry, dict):
        return None
    if geometry.get("type") == "GeometryCollection":
        for g in geometry.get("geometries", []):
            p = _first_point(g)
            if p:
                return p
        return None
    coords = geometry.get("coordinates")
    while isinstance(coords, list) and coords and isinstance(coords[0], list):
        coords = coords[0]
    if isinstance(coords, list) and len(coords) >= 2 and all(isinstance(c, (int, float)) for c in coords[:2]):
        return coords[0], coords[1]
    return None


def _in_bbox(lat, lng, bbox, margin=0.0):
    return (bbox["south"] - margin <= lat <= bbox["north"] + margin and
            bbox["west"] - margin <= lng <= bbox["east"] + margin)


def parse_viz(data, bbox, now_iso):
    features = data.get("features", []) if isinstance(data, dict) else data
    items = []
    total = 0
    for f in features or []:
        total += 1
        props = f.get("properties", f) if isinstance(f, dict) else {}
        point = _first_point(f.get("geometry")) if isinstance(f, dict) else None
        if not point:
            continue
        a, b = float(point[0]), float(point[1])
        lat, lng = (b, a) if _in_bbox(b, a, bbox) or not _in_bbox(a, b, bbox) else (a, b)
        if not _in_bbox(lat, lng, bbox):
            continue
        validity = props.get("validity") or {}
        if not isinstance(validity, dict) or not validity:
            validity = {"from": props.get("from") or props.get("start") or props.get("valid_from") or props.get("beginn"),
                        "to": props.get("to") or props.get("end") or props.get("valid_to") or props.get("ende")}
        street = props.get("street") or props.get("strasse") or ""
        section = props.get("section") or props.get("abschnitt") or ""
        content = props.get("content") or props.get("description") or props.get("beschreibung") or ""
        subtype = props.get("subtype") or props.get("type") or "Baustelle"
        title = " – ".join(x for x in (str(subtype).strip().capitalize(), street.strip()) if x) or "Baustelle"
        text = " ".join(x for x in (section.strip(), str(content).strip()) if x)
        start = _to_utc_iso(validity.get("from")) if isinstance(validity, dict) else None
        end = _to_utc_iso(validity.get("to")) if isinstance(validity, dict) else None
        uid = str(props.get("id") or props.get("lms_id") or "%s|%s|%s" % (street, section, start))
        items.append({
            "uid": uid, "titel": title, "text": text, "url": "https://viz.berlin.de/traffic-in-berlin/construction-sites-and-roadblocks/",
            "datum": start or now_iso, "gueltig_bis": end, "lat": lat, "lng": lng, "ort": street or None,
        })
    return items, total


def fetch_viz(source, ctx):
    last_error = None
    for url in source["data_urls"]:
        try:
            data = ctx.http_json(url)
        except netutil.FetchError as exc:
            last_error = exc
            continue
        orte = ctx.source_orte(source)
        boxen = [ctx.config[o]["bbox"] for o in orte]
        rahmen = {k: (min if k in ("south", "west") else max)(b[k] for b in boxen) for k in ("south", "north", "west", "east")}
        # Rahmen etwas größer als die Suchbereiche: über die Zuordnung entscheidet die Ortsgrenze samt Puffer
        rahmen = {k: v + (-0.005 if k in ("south", "west") else 0.005) for k, v in rahmen.items()}
        roh, total = parse_viz(data, rahmen, ctx.now_iso())
        items = []
        for it in roh:
            it["orte"] = geo.orte_am_punkt(it["lat"], it["lng"], ctx.config, orte)
            if it["orte"]:
                items.append(it)
        feats = data.get("features", []) if isinstance(data, dict) else []
        keys = sorted((feats[0].get("properties") or {}).keys()) if feats and isinstance(feats[0], dict) else []
        return items, {"gefunden": total, "relevant": len(items), "quelle": url, "felder": ", ".join(keys)[:200]}
    raise last_error or netutil.FetchError("keine Daten-Adresse konfiguriert")


# --------------------------------------------------------------------------- Baustellen Brandenburg (Geoportal, OGC API Features)
def _bb_text(text):
    text = _unescape(_unescape(str(text or "")))
    text = re.sub(r"[-=]>|=?\s*und\s+gt;", "→", text)  # im Dienst teils zerlegte Pfeile
    return "\n".join(z for z in (re.sub(r"\s+", " ", x).strip() for x in re.split(r"[\r\n]+|<br\s*/?>", text)) if z)


def _linien_punkte(geom):
    """Alle (lat, lng) einer GeoJSON-Geometrie."""
    out = []

    def geh(c):
        if isinstance(c, list) and len(c) >= 2 and all(isinstance(x, (int, float)) for x in c[:2]):
            out.append((c[1], c[0]))
        elif isinstance(c, list):
            for x in c:
                geh(x)
    geh((geom or {}).get("coordinates"))
    return out


def parse_baustellen_bb(data, config, source, now):
    """GeoJSON des Landesbetriebs -> Meldungen im Umkreis. Teilstücke derselben Baustelle (Nummer_1, _2 ...) werden zusammengefasst."""
    if not isinstance(data, dict) or not isinstance(data.get("features"), list):
        raise netutil.FetchError("Baustellen Brandenburg: unerwartetes Datenformat")
    heute, bald = now.strftime("%Y-%m-%d"), (now + timedelta(days=60)).strftime("%Y-%m-%d")
    mitte, umkreis = config[source["umkreis_ort"]]["grenze"], source["umkreis_m"]
    gruppen = {}
    for f in data["features"]:
        p, punkte = f.get("properties") or {}, _linien_punkte(f.get("geometry"))
        beginn, ende = str(p.get("Baustellen_Beginn") or "")[:10], str(p.get("Baustellen_Ende") or "")[:10]
        if not punkte or not re.match(r"^\d{4}-\d\d-\d\d$", beginn) or beginn > bald or (ende and ende < heute):
            continue
        abstand, punkt = min((geo._abstand_m(a, b, mitte), (a, b)) for a, b in punkte)
        if abstand > umkreis:
            continue
        # Der Feldname ist im Dienst falsch geschrieben ("Straßenummner"); eine Korrektur dort soll nichts kaputt machen
        strasse = next((str(v).strip() for k, v in p.items() if k.lower().startswith("straße") and v), "")
        text = _bb_text(p.get("Verkehrsinformation"))
        key = (re.sub(r"_\d+$", "", str(p.get("ID") or f.get("id") or "")), strasse, text)
        g = gruppen.setdefault(key, {"abstand": abstand, "punkt": punkt, "beginn": beginn, "ende": ende, "stand": "", "ort": p.get("Ortsangabe") or ""})
        if abstand < g["abstand"]:
            g["abstand"], g["punkt"] = abstand, punkt
        g["beginn"], g["ende"] = min(g["beginn"], beginn), max(g["ende"], ende)
        g["stand"] = max(g["stand"], str(p.get("Zeitstempel") or "")[:10])
    out = []
    for (nummer, strasse, text), g in gruppen.items():
        ort = re.sub(r"\s*(?:\([^)]*\))?\s*(?:\d+\s*m\.?)?\s*$", "", str(g["ort"])).strip()
        zeilen = text.split("\n") if text else []
        was = zeilen[0].rstrip(":. ") if zeilen else "Baustelle"
        if len(was) > 90:
            was = was[:87].rsplit(" ", 1)[0] + " …"
        geplant, offen = g["beginn"] > heute, not g["ende"] or g["ende"] >= "2900"
        tag = lambda d: ".".join(reversed(d.split("-")))
        zeitraum = ("Geplant ab " if geplant else "Seit ") + tag(g["beginn"]) + (", Ende offen." if offen else ", voraussichtlich bis %s." % tag(g["ende"]))
        out.append({
            "uid": "%s|%s|%s" % (nummer, strasse, g["beginn"]), "titel": "%s%s%s" % ("Geplant: " if geplant else "", strasse + ": " if strasse else "", was),
            "text": (zeitraum + " " + " ".join(zeilen[1:] or zeilen))[:3500], "url": source["url"],
            "datum": (g["stand"] or heute) if geplant else g["beginn"], "laeuft_bis": None if geplant or offen else g["ende"],
            "ort": ", ".join(x for x in (strasse, ort) if x) or None, "lat": round(g["punkt"][0], 6), "lng": round(g["punkt"][1], 6)})
    return out


def fetch_baustellen_bb(source, ctx):
    b, rand = ctx.config[source["umkreis_ort"]]["bbox"], source["umkreis_m"] / 111000.0
    url = "%s?%s" % (source["data_url"], urlencode({"f": "json", "limit": 200, "bbox": "%.4f,%.4f,%.4f,%.4f" % (
        b["west"] - rand * 1.7, b["south"] - rand, b["east"] + rand * 1.7, b["north"] + rand)}))
    data = ctx.http_json(url)
    items = parse_baustellen_bb(data, ctx.config, source, ctx.now)
    for it in items:
        abstand = {o: geo._abstand_m(it["lat"], it["lng"], ctx.config[o]["grenze"]) for o in ctx.source_orte(source)}
        # Vor den Toren (in keinem der Orte) zählt ein weiterer Abstand als an der Grenze zwischen zwei Orten
        puffer = source.get("zuordnung_m", geo.GRENZ_PUFFER_M) if min(abstand.values()) > geo.GRENZ_PUFFER_M else geo.GRENZ_PUFFER_M
        it["orte"] = [o for o in abstand if o == source["umkreis_ort"] or abstand[o] <= puffer]
    return items, {"gefunden": len(data["features"]), "relevant": len(items)}


def parse_autobahn(data, source, now):
    """Baustellen und Sperrungen der Autobahn GmbH im Kartenausschnitt; beide Fahrtrichtungen derselben Arbeit werden zusammengefasst."""
    if not isinstance(data, dict) or not any(isinstance(data.get(k), list) for k in ("roadworks", "closure")):
        raise netutil.FetchError("Autobahn: unerwartetes Datenformat")
    b, out = source["ausschnitt"], {}
    heute, bald = now.strftime("%Y-%m-%d"), (now + timedelta(days=60)).strftime("%Y-%m-%d")
    for art in ("roadworks", "closure"):
        for e in data.get(art) or []:
            punkte = [p for p in _linien_punkte(e.get("geometry")) if geo.in_bbox(p[0], p[1], b)]
            zeilen = [str(z).strip() for z in e.get("description") or []]
            kopf = zeilen[:zeilen.index("")] if "" in zeilen else zeilen  # erster Absatz: die Zeiträume
            tage = ["20%s-%s-%s" % (j, m, t) for z in kopf if "Gesamtmaßnahme" not in z for t, m, j in re.findall(r"\b(\d\d)\.(\d\d)\.(\d\d)\b", z)]
            if not punkte or not tage or min(tage) > bald or max(tage) < heute:
                continue
            zeiten = [z.rstrip(".") for z in kopf if re.search(r"\d\d\.\d\d\.\d\d", z)]
            rest = [z for z in zeilen[len(kopf):] if z]
            grund = rest[-1] if rest else "Bauarbeiten"
            key = (str(e.get("identifier") or "").split("--")[0], grund, tuple(zeiten))
            g = out.setdefault(key, {"beginn": min(tage), "ende": max(tage), "punkt": punkte[len(punkte) // 2], "wo": [], "lage": [], "zu": False})
            wo = re.sub(r"\s+", " ", str(e.get("title") or "Autobahn")).strip()
            if wo not in g["wo"]:
                g["wo"].append(wo)
            g["lage"] += [z for z in rest[:-1] if z not in g["lage"]]
            g["zu"] = g["zu"] or art == "closure" or str(e.get("isBlocked")).lower() == "true"
    items = []
    for (nummer, grund, zeiten), g in out.items():
        geplant = g["beginn"] > heute
        titel = "%s%s%s – %s" % ("Geplant: " if geplant else "", "Sperrung " if g["zu"] else "", g["wo"][0].replace(" | ", " "), grund)
        items.append({"uid": "autobahn:%s:%s%s" % (nummer, hashlib.md5("|".join((grund,) + zeiten).encode("utf-8")).hexdigest()[:10], ":geplant" if geplant else ""),
                      "titel": titel[:160], "text": " · ".join(list(zeiten) + g["lage"])[:3500], "url": source["url"], "termine": [],
                      "datum": now.strftime("%Y-%m-%d") if geplant else g["beginn"], "laeuft_bis": None if geplant else g["ende"],
                      "ort": g["wo"][0].replace(" | ", ", "), "lat": round(g["punkt"][0], 6), "lng": round(g["punkt"][1], 6)})
    return items


def fetch_autobahn(source, ctx):
    zusammen = {"roadworks": [], "closure": []}
    for url in source["api_urls"]:
        data = ctx.http_json(url)
        if not isinstance(data, dict) or not any(isinstance(data.get(k), list) for k in zusammen):
            raise netutil.FetchError("Autobahn: unerwartetes Datenformat")
        for k in zusammen:
            zusammen[k] += data.get(k) or []
    items = parse_autobahn(zusammen, source, ctx.now)
    return items, {"gefunden": sum(map(len, zusammen.values())), "relevant": len(items)}


_BAUTHEMA_RE = re.compile(r"baustelle|bauarbeiten|bauabschnitt|ausbauarbeiten|straßenbau|straßensanierung|fahrbahn|gehwegbau|sperrung|gesperrt|umleitung|halbseitig|"
                          r"verkehrseinschränkung|einschränkungen im verkehr|rohrbruch|leitungsarbeiten|kanalarbeiten|kanalreinigung|\bEÜ\b|eisenbahnüberführung", re.IGNORECASE)


def parse_datumsliste(html_src, base_url, pfad):
    """Nachrichtenliste, in der vor jedem Link das Datum steht (Stadt Hohen Neuendorf)."""
    out = []
    for m in re.finditer(r"(\d\d)\.(\d\d)\.(\d{4})((?:(?!\d\d\.\d\d\.\d{4}).){0,800}?)<a\b[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", html_src or "", re.DOTALL):
        url, titel = urljoin(base_url, _unescape(m.group(5))), html_to_text(m.group(6)).replace("\n", " ").strip()
        if pfad in url and titel and url not in [e["url"] for e in out]:
            out.append({"url": url, "titel": titel, "text": "", "datum": "%s-%s-%s" % (m.group(3), m.group(2), m.group(1))})
    return out


def _artikel_text(page, titel):
    """Inhalt des <article>-Bereichs ohne Überschrift und ohne die Datumszeile am Anfang."""
    m = re.search(r"<article\b[^>]*>(.*?)</article>", page or "", re.DOTALL | re.IGNORECASE)
    if not m:
        return ""
    text = html_to_text(re.sub(r"<h1\b.*?</h1>", " ", m.group(1), flags=re.DOTALL | re.IGNORECASE)).strip()
    return re.sub(r"^\((?:Update vom )?\d{1,2}\. \w+ \d{4}\)\s*", "", text)


def fetch_gemeinde_baustellen(source, ctx):
    """Nachbargemeinden: aus den allgemeinen Nachrichten nur Baustellen und Sperrungen übernehmen."""
    grenze = (ctx.now - timedelta(days=ctx.config.get("retention_days", 120))).strftime("%Y-%m-%d")
    if source.get("feed_url"):
        try:
            liste = parse_feed(ctx.http_text(source["feed_url"]))
        except ET.ParseError as exc:
            raise netutil.FetchError("Feed nicht lesbar: %s" % exc)
    else:
        liste = parse_datumsliste(ctx.http_text(source["listing_url"]), source["listing_url"], source["link_pfad"])
    if not liste:
        raise netutil.FetchError("keine Nachrichten auf der Übersichtsseite erkannt")
    stats, items = {"gefunden": len(liste), "geladen": 0, "relevant": 0}, []
    for e in liste:
        if (e["datum"] or "9")[:10] < grenze or ausgeblendet(e, source) or not _BAUTHEMA_RE.search(e["titel"] + "\n" + e["text"]):
            continue
        stats["relevant"] += 1
        key = "%s#%s" % (e["url"], (e["datum"] or "")[:10])  # die Gemeinde schreibt Artikel fort: neues Datum = neu lesen
        if ctx.is_known(key, source):
            continue
        text = e["text"]
        if not source.get("feed_url"):
            if stats["geladen"] >= 4 or ctx.fetched_articles >= ctx.max_new:
                continue  # der nächste Lauf macht weiter
            ctx.fetched_articles += 1
            stats["geladen"] += 1
            time.sleep(source.get("pause_s", 0))  # Wunsch der Seite (robots.txt): Abstand zwischen zwei Abrufen
            try:
                text = _artikel_text(ctx.http_text(e["url"]), e["titel"])
            except netutil.FetchError:
                continue
        ctx.seen[key] = {"relevant": True, "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
        items.append({"uid": e["url"], "titel": e["titel"], "text": text or e["titel"], "url": e["url"], "datum": e["datum"] or ctx.now_iso()})
    return items, stats


def parse_nina(data, now_iso):
    """NINA-Dashboard (Bundesamt für Bevölkerungsschutz): Liste aktiver Warnungen für eine Region."""
    items = []
    if not isinstance(data, list):
        return items
    for w in data:
        if not isinstance(w, dict):
            continue
        payload = w.get("payload") if isinstance(w.get("payload"), dict) else {}
        inner = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if str(inner.get("msgType") or "").lower() == "cancel":
            continue
        wid = str(w.get("id") or payload.get("id") or "")
        title = ((w.get("i18nTitle") or {}).get("de") if isinstance(w.get("i18nTitle"), dict) else None) or inner.get("headline")
        if not wid or not title:
            continue
        bits = []
        if inner.get("provider"):
            bits.append("Quelle: %s" % inner["provider"])
        if inner.get("severity"):
            bits.append("Warnstufe: %s" % inner["severity"])
        area = inner.get("area")
        if isinstance(area, dict) and area.get("data"):
            bits.append("Gebiet: %s" % area["data"])
        items.append({
            "uid": wid,
            "titel": "⚠ " + str(title).strip(),
            "text": ". ".join(bits) or "Amtliche Warnmeldung. Einzelheiten in der Warn-App NINA.",
            "url": "https://warnung.bund.de/",
            "datum": _to_utc_iso(w.get("sent")) or now_iso,
            "ort": "Berlin (Warnung)",
        })
    return items


def fetch_nina(source, ctx):
    last_error = None
    for url in source["data_urls"]:
        try:
            data = ctx.http_json(url)
        except netutil.FetchError as exc:
            last_error = exc
            continue
        items = parse_nina(data, ctx.now_iso())
        for it in items:
            it["ort"] = source.get("ort_name") or it["ort"]
        return items, {"gefunden": len(data) if isinstance(data, list) else 0, "relevant": len(items), "quelle": url}
    raise last_error or netutil.FetchError("keine Daten-Adresse konfiguriert")


# --------------------------------------------------------------------------- Berlin-Veranstaltungskalender
class _KalenderParser(HTMLParser):
    """Liest die Trefferliste von berlin.de/land/kalender: Links mit 'detail=<ID>' gruppieren die Einträge."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.groups = []      # [{"id","href","titel","chunks":[...]}]
        self._cur = None
        self._href = None
        self._anchor = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        if tag == "a":
            href = dict(attrs).get("href") or ""
            self._href, self._anchor = href, []
            m = re.search(r"[?&]detail=(\d+)", href)
            if m and (self._cur is None or self._cur["id"] != m.group(1)):
                self._cur = {"id": m.group(1), "href": href, "titel": "", "chunks": []}
                self.groups.append(self._cur)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
        if tag == "a":
            text = re.sub(r"\s+", " ", "".join(self._anchor)).strip()
            if self._cur is not None and self._href and "detail=" in self._href and text \
                    and not self._cur["titel"] and not text.lower().startswith("zur veranstaltung"):
                self._cur["titel"] = text
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._href is not None:
            self._anchor.append(data)
        if self._cur is not None:
            self._cur["chunks"].append(data)


_TERMIN_RE = re.compile(r"Termin:\s*(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{1,2}:\d{2})(?:\s*-\s*(\d{1,2}:\d{2}))?)?")
_ORT_RE = re.compile(r"Veranstaltungsort:\s*(.+?)\s*(?:Zur Veranstaltung|$)", re.DOTALL)


def parse_kalender(html_src, base_url):
    """-> [{'id','titel','url','tag' (ISO-Datum),'von','bis','ort'}]"""
    parser = _KalenderParser()
    parser.feed(html_src or "")
    parser.close()
    out = []
    for g in parser.groups:
        text = re.sub(r"\s+", " ", " ".join(g["chunks"])).strip()
        t = _TERMIN_RE.search(text)
        if not g["titel"] or not t:
            continue
        o = _ORT_RE.search(text)
        out.append({
            "id": g["id"], "titel": g["titel"], "url": urljoin(base_url, g["href"]),
            "tag": "%s-%s-%s" % (t.group(3), t.group(2), t.group(1)),
            "von": t.group(4), "bis": t.group(5),
            "ort": re.sub(r"\s+", " ", o.group(1)).strip() if o else "",
        })
    return out


def fetch_kalender(source, ctx):
    """Veranstaltungskalender des Bezirks (Stadtbibliothek u. a.): nur Einträge mit Frohnau-Bezug,
    je Serie (gleicher Titel und Ort) höchstens 'max_per_serie' kommende Termine."""
    template = source["listing_url"]
    size = source.get("page_size", 10)
    heute = ctx.now.strftime("%d.%m.%Y")
    events, seen_ids, pages, per_page, misses = [], set(), 0, [], 0
    for page in range(source.get("max_pages", 12)):
        url = template.format(heute=heute, ls=page * size)
        try:
            html_src = ctx.http_text(url)
        except netutil.FetchError:
            if page == 0:
                raise
            break
        found = parse_kalender(html_src, url)
        pages += 1
        fresh = [e for e in found if e["id"] not in seen_ids]
        per_page.append(len(fresh))
        for e in fresh:
            seen_ids.add(e["id"])
        events.extend(fresh)
        # Nur bei zwei Seiten ohne neue Einträge hintereinander aufhören (eine kurze Seite allein ist kein Ende)
        misses = misses + 1 if not fresh else 0
        if misses >= 2:
            break
    relevant = [e for e in events if mentions_frohnau(e["titel"] + "\n" + e["ort"], ctx.keywords)]
    relevant.sort(key=lambda e: (e["tag"], e["von"] or ""))
    per_serie, items = {}, []
    for e in relevant:
        key = (e["titel"].lower(), e["ort"].lower())
        if per_serie.get(key, 0) >= source.get("max_per_serie", 3):
            continue
        per_serie[key] = per_serie.get(key, 0) + 1
        zeit = ""
        if e["von"]:
            zeit = e["von"] + ("–" + e["bis"] if e["bis"] else "") + " Uhr"
        items.append({
            "uid": "kalender:" + e["id"], "titel": e["titel"],
            "text": " · ".join(x for x in (e["ort"], zeit) if x),
            "url": e["url"], "datum": ctx.now_iso(), "termine": [e["tag"]], "termin_zeit": zeit or None,
            "ort": None,
        })
    stats = {"gefunden": len(events), "relevant": len(items), "seiten": pages, "je_seite": per_page}
    if events:  # Diagnose: welcher Zeitraum wurde gelesen?
        tage = sorted(e["tag"] for e in events)
        stats["zeitraum"] = tage[0] + " bis " + tage[-1]
        stats["orte"] = sorted({e["ort"] for e in events})[:12]
    return items, stats


# --------------------------------------------------------------------------- Veranstaltungsseite eines Hauses (z. B. Centre Bagatelle)
class _CardParser(HTMLParser):
    """Sammelt je Link die Textstücke darin, die Überschrift und die Textstücke direkt davor."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.cards = []          # {"href","chunks","heading","pre"}
        self._recent = []        # letzte Textstücke außerhalb von Links
        self._cur = None
        self._head = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag == "a" and self._cur is None:
            self._cur = {"href": dict(attrs).get("href") or "", "chunks": [], "heading": "", "pre": self._recent[-4:]}
            self._recent = []
        elif tag in ("h1", "h2", "h3", "h4", "h5") and self._cur is not None and not self._cur["heading"]:
            self._head = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)
        elif tag in ("h1", "h2", "h3", "h4", "h5") and self._head is not None and self._cur is not None:
            self._cur["heading"] = re.sub(r"\s+", " ", "".join(self._head)).strip()
            self._head = None
        elif tag == "a" and self._cur is not None:
            self.cards.append(self._cur)
            self._cur = None

    def handle_data(self, data):
        if self._skip:
            return
        text = re.sub(r"\s+", " ", data).strip()
        if not text:
            return
        if self._cur is not None:
            self._cur["chunks"].append(text)
            if self._head is not None:
                self._head.append(data)
        else:
            self._recent.append(text)
            self._recent = self._recent[-8:]



class _TitleParser(HTMLParser):
    """Liest den Seitentitel einer Einzelseite: bevorzugt og:title, dann die erste Überschrift, dann <title>."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.og = ""
        self.h1 = ""
        self.title = ""
        self._in = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (a.get("property") or a.get("name")) in ("og:title", "twitter:title") and not self.og:
            self.og = (a.get("content") or "").strip()
        elif tag == "h1" and not self.h1:
            self._in = "h1"
        elif tag == "title" and not self.title:
            self._in = "title"

    def handle_endtag(self, tag):
        if tag in ("h1", "title"):
            self._in = None

    def handle_data(self, data):
        if self._in == "h1":
            self.h1 += data
        elif self._in == "title":
            self.title += data


def parse_page_title(html_src, site_words=()):
    parser = _TitleParser()
    parser.feed(html_src or "")
    parser.close()
    for raw in (parser.og, parser.h1, parser.title):
        t = re.sub(r"\s+", " ", raw or "").strip()
        # Anhängsel wie " – Centre Bagatelle" oder " | Kulturhaus" entfernen
        parts = re.split(r"\s+[|–—-]\s+", t)
        while len(parts) > 1 and any(w.lower() in parts[-1].lower() for w in site_words):
            parts.pop()
        t = " - ".join(parts) if len(parts) > 1 and parts[-1] != t else (parts[0] if parts else t)
        if len(t) > 2:
            return t
    return ""


_DATUMSTEIL_RE = re.compile(
    r"^(montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|mo|di|mi|do|fr|sa|so|"
    r"\d{1,2}\.?|jan|feb|mär|mrz|apr|mai|jun|jul|aug|sep|okt|nov|dez)[.,]?$", re.IGNORECASE)

_ZEIT_RE = re.compile(r"\b(\d{1,2})[:.](\d{2})\s*Uhr\b")


def parse_event_cards(html_src, base_url, link_re, exclude_prefixes, today):
    """Liest Veranstaltungskarten: Links auf Unterseiten, in deren Nähe ein Datum steht.
    -> [{'titel','url','tag','zeit','info'}] (nur Termine ab heute)."""
    parser = _CardParser()
    parser.feed(html_src or "")
    parser.close()
    out, seen = [], set()
    for card in parser.cards:
        url = urljoin(base_url, card["href"]).split("#")[0]
        if not link_re.search(url):
            continue
        parts = [x for x in urlparse(url).path.split("/") if x]
        if not parts or parts[0] in exclude_prefixes:
            continue
        for chunks in (card["chunks"], card["pre"]):  # Datum zuerst im Link, sonst direkt davor
            text = " ".join(chunks)
            tage = textutil.find_event_dates(text, today)
            if tage:
                break
        else:
            continue
        zeit = _ZEIT_RE.search(text)
        titel = card["heading"]
        if not titel:  # kein Überschriften-Tag: kürzestes sinnvolles Textstück ohne Datum
            cands = [c for c in card["chunks"] if not textutil.find_event_dates(c, today) and len(c) > 3 and not _ZEIT_RE.search(c)]
            titel = max(cands[:3], key=len) if cands else ""
        if not titel or (url, tage[0]) in seen:
            continue
        seen.add((url, tage[0]))
        info = [c for c in card["chunks"] if c != titel and not _DATUMSTEIL_RE.match(c) and not textutil.find_event_dates(c, today)
                and not _ZEIT_RE.fullmatch(c)]
        out.append({"titel": titel, "url": url, "tag": tage[0],
                    "zeit": ("%s:%s Uhr" % (zeit.group(1).zfill(2), zeit.group(2))) if zeit else None,
                    "info": " · ".join(info)[:200]})
    return out


def fetch_veranstaltungsseite(source, ctx):
    link_re = re.compile(source["link_pattern"])
    exclude = set(source.get("exclude_prefixes", []))
    today = ctx.now.date()
    events, errors, ohne = [], [], 0
    for url in source["listing_urls"]:
        try:
            html_src = ctx.http_text(url)
        except netutil.FetchError as exc:
            errors.append(exc)
            continue
        events.extend(parse_event_cards(html_src, url, link_re, exclude, today))
    if errors and len(errors) == len(source["listing_urls"]):
        raise errors[0]
    items, seen = [], set()
    budget = source.get("max_detail_per_run", 30)
    holt = 0
    for e in sorted(events, key=lambda x: (x["tag"], x.get("zeit") or "")):
        key = (e["url"], e["tag"])
        if key in seen or len(items) >= source.get("max_items", 30):
            continue
        seen.add(key)
        # Der echte Titel steht auf der Einzelseite; einmal geholt, wird er gemerkt.
        known = ctx.seen.get(e["url"]) or {}
        if known.get("titel"):
            e["titel"] = known["titel"]
        elif budget > 0:
            budget -= 1
            try:
                t = parse_page_title(ctx.http_text(e["url"]), source.get("site_words", ()))
            except netutil.FetchError:
                t = ""
            if t:
                holt += 1
                e["titel"] = t
                ctx.seen[e["url"]] = {"relevant": True, "t": ctx.now_iso(), "kw": "titel", "titel": t}
        place = source.get("ort_name") or ""
        items.append({
            "uid": "veranstaltung:%s:%s" % (e["url"], e["tag"]), "titel": e["titel"],
            "text": " · ".join(x for x in (place, e["zeit"], e["info"]) if x),
            "url": e["url"], "datum": ctx.now_iso(), "termine": [e["tag"]], "termin_zeit": e["zeit"], "ort": None,
        })
    stats = {"gefunden": len(events), "relevant": len(items), "titel_neu": holt}
    if items:
        stats["zeitraum"] = items[0]["termine"][0] + " bis " + items[-1]["termine"][0]
    return items, stats


# --------------------------------------------------------------------------- Neuigkeitenliste eines Vereins (z. B. Frohnauer SC)
_PUB_DATE_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(20\d{2})\b")


def parse_news_cards(html_src, base_url, link_re, today):
    """Liest eine Neuigkeitenliste: Links auf Meldungen, in deren Nähe das Veröffentlichungsdatum steht.
    Einträge ohne Datum werden ausgelassen. -> [{'titel','url','tag','info'}]"""
    parser = _CardParser()
    parser.feed(html_src or "")
    parser.close()
    out, seen = [], set()
    for card in parser.cards:
        url = urljoin(base_url, card["href"]).split("#")[0]
        if not link_re.search(url) or url in seen:
            continue
        tag = None
        for chunks in (card["chunks"], card["pre"]):
            m = _PUB_DATE_RE.search(" ".join(chunks))
            if m:
                try:
                    tag = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
                except ValueError:
                    tag = None
                break
        if tag is None or tag > today:
            continue
        titel = card["heading"]
        rest = [c for c in card["chunks"] if not _PUB_DATE_RE.search(c) and len(c) > 1]
        if not titel and rest:
            titel = max(rest, key=len)
        if not titel:
            continue
        seen.add(url)
        info = [c for c in rest if c != titel]
        out.append({"titel": titel, "url": url, "tag": tag.isoformat(), "info": " · ".join(info)[:120]})
    return out


def fetch_newsliste(source, ctx):
    link_re = re.compile(source["link_pattern"])
    today = ctx.now.date()
    entries, errors = [], []
    for url in source["listing_urls"]:
        try:
            entries.extend(parse_news_cards(ctx.http_text(url), url, link_re, today))
        except netutil.FetchError as exc:
            errors.append(exc)
    if errors and len(errors) == len(source["listing_urls"]):
        raise errors[0]
    items, seen = [], set()
    for e in sorted(entries, key=lambda x: x["tag"], reverse=True):
        if e["url"] in seen or len(items) >= source.get("max_items", 15):
            continue
        seen.add(e["url"])
        ort = source.get("ort_name") or ""
        items.append({"uid": e["url"], "titel": e["titel"],
                      "text": " · ".join(x for x in (ort, e["info"]) if x),
                      "url": e["url"], "datum": e["tag"] + "T12:00:00+00:00"})
    stats = {"gefunden": len(entries), "relevant": len(items)}
    if items:
        stats["zeitraum"] = items[-1]["datum"][:10] + " bis " + items[0]["datum"][:10]
    return items, stats


# --------------------------------------------------------------------------- Landeskirchen-Terminportal (ekbo-termine.de), Wochenübersichten
_EKBO_LINK_RE = re.compile(r"veranstaltung_im_detail(\d+)\.html")
_EKBO_TITLE_RE = re.compile(
    r"^\s*(?:[A-Za-zäöüÄÖÜ]{2,},\s*)?(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\s+(\d{1,2})(?::(\d{2}))?\s*Uhr)?\s*:\s*(.+?)\s*$")
_WOCHE_RE = re.compile(r"Woche vom (\d{2}\.\d{2}\.\d{4}) bis (\d{2}\.\d{2}\.\d{4})")


def parse_ekbo_week(html_src):
    """-> ([(id, fenstertext)], 'Zeitraum der Woche' oder None). Fenster = Text rund um den Link zur Einzelseite."""
    out, seen = [], set()
    for m in _EKBO_LINK_RE.finditer(html_src or ""):
        if m.group(1) in seen:
            continue
        seen.add(m.group(1))
        window = html_src[max(0, m.start() - 700): m.end() + 1000]
        out.append((m.group(1), html_to_text(window)))
    w = _WOCHE_RE.search(html_to_text(html_src or ""))
    return out, ("%s bis %s" % (w.group(1), w.group(2)) if w else None)


def parse_ekbo_detail(html_src, today):
    """Liest eine Einzelseite: Titel der Form 'So, 15.2.2026 10 Uhr : Gottesdienst'. -> dict oder None"""
    tp = _TitleParser()
    tp.feed(html_src or "")
    tp.close()
    for raw in (tp.og, tp.title, tp.h1):
        m = _EKBO_TITLE_RE.match(re.sub(r"\s+", " ", raw or "").replace(" | EKBO", ""))
        if not m:
            continue
        try:
            tag = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            continue
        zeit = None
        if m.group(4):
            zeit = "%s:%s Uhr" % (m.group(4).zfill(2), m.group(5) or "00")
        return {"tag": tag.isoformat(), "zeit": zeit, "titel": m.group(6)}
    return None


def fetch_ekbo_wochen(source, ctx):
    today = ctx.now.date()
    base = source["week_url"]
    kandidaten, wochen, fehler, gelesen = [], [], [], 0
    for n in range(int(source.get("weeks_from", 0)), int(source.get("weeks_to", 8)) + 1):
        try:
            page = ctx.http_text(base.format(week=n))
        except netutil.FetchError as exc:
            fehler.append(exc)
            continue
        gelesen += 1
        entries, zeitraum = parse_ekbo_week(page)
        if zeitraum:
            wochen.append(zeitraum)
        for ev_id, text in entries:
            if ev_id not in [k[0] for k in kandidaten] and mentions_frohnau(text, ctx.keywords):
                kandidaten.append((ev_id, text))
    if fehler and not gelesen:
        raise fehler[0]
    items, budget = [], source.get("max_detail_per_run", 25)
    pruefen = 0
    for ev_id, _ in kandidaten:
        url = source["detail_url"].format(id=ev_id)
        known = ctx.seen.get(url) or {}
        if not known.get("ev") and known.get("kw") == ctx.kw_hash and known.get("relevant") is False:
            continue
        ev = known.get("ev")
        if not ev:
            if budget <= 0:
                continue
            budget -= 1
            pruefen += 1
            try:
                page = ctx.http_text(url)
            except netutil.FetchError:
                continue
            det = parse_ekbo_detail(page, today)
            body = html_to_text(page)
            if not det or not mentions_frohnau(body, ctx.keywords):
                ctx.seen[url] = {"relevant": False, "t": ctx.now_iso(), "kw": ctx.kw_hash}
                continue
            ort = (source.get("ort_name") or "") if "zeltinger platz" in body.lower() else ""
            ev = {"titel": det["titel"], "tag": det["tag"], "zeit": det["zeit"],
                  "text": " · ".join(x for x in (ort, det["zeit"] or "") if x)}
            ctx.seen[url] = {"relevant": True, "t": ctx.now_iso(), "kw": ctx.kw_hash, "ev": ev}
        if ev["tag"] < today.isoformat():
            continue
        items.append({"uid": "ekbo:" + ev_id, "titel": ev["titel"], "text": ev["text"], "url": url,
                      "datum": ctx.now_iso(), "termine": [ev["tag"]], "termin_zeit": ev["zeit"], "ort": None})
        if len(items) >= source.get("max_items", 30):
            break
    items.sort(key=lambda i: (i["termine"][0], i.get("termin_zeit") or ""))
    stats = {"gefunden": len(kandidaten), "relevant": len(items), "wochen_gelesen": gelesen, "neu_geprueft": pruefen}
    if wochen:
        stats["wochen"] = wochen[0].split(" bis ")[0] + " … " + wochen[-1].split(" bis ")[-1]
    if items:
        stats["zeitraum"] = items[0]["termine"][0] + " bis " + items[-1]["termine"][0]
    return items, stats


# --------------------------------------------------------------------------- ChurchDesk-Termin-Widget (z. B. Ev. Kirchengemeinde Frohnau)
_NEXT_DATA_RE = re.compile(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL)


def _berlin_local(iso_utc):
    """'2026-12-31T17:00:00.000Z' -> (datum 'YYYY-MM-DD', 'HH:MM') in Berliner Ortszeit."""
    dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
    try:
        from zoneinfo import ZoneInfo
        local = dt.astimezone(ZoneInfo("Europe/Berlin"))
    except Exception:  # ohne Zeitzonendatenbank: Sommerzeit nach EU-Regel (letzter Sonntag März/Oktober)
        def last_sunday(year, month):
            d = date(year, month, 31)
            while d.weekday() != 6:
                d = date.fromordinal(d.toordinal() - 1)
            return d
        y = dt.year
        start = datetime(y, 3, last_sunday(y, 3).day, 1, 0, tzinfo=timezone.utc)
        end = datetime(y, 10, last_sunday(y, 10).day, 1, 0, tzinfo=timezone.utc)
        offset = 2 if start <= dt < end else 1
        local = (dt.replace(tzinfo=None) + timedelta(hours=offset))
    return local.strftime("%Y-%m-%d"), local.strftime("%H:%M")


def parse_churchdesk_widget(html_src):
    """Liest das eingebettete JSON (__NEXT_DATA__) der Widget-Seite. -> (items, seite, seiten_gesamt)"""
    m = _NEXT_DATA_RE.search(html_src or "")
    if not m:
        raise netutil.FetchError("Widget-Seite ohne __NEXT_DATA__ (Seitenaufbau geändert oder Zugriff blockiert)")
    try:
        data = json.loads(m.group(1))
        props = data["props"]["pageProps"]
        widget = props["widget"]
        return widget["items"], int(widget.get("pageNumber") or props.get("pageNumber") or 1), int(widget.get("totalPages") or 1)
    except (ValueError, KeyError, TypeError) as exc:
        raise netutil.FetchError("Widget-Daten nicht lesbar: %s" % exc)


def _churchdesk_pages(source, ctx):
    """Liest die Seiten eines ChurchDesk-Widgets. -> (items, gelesene Seiten, Seiten gesamt)"""
    raw, pages, total_pages = [], 0, 1
    for n in range(1, int(source.get("max_pages", 6)) + 1):
        try:
            items, _, total_pages = parse_churchdesk_widget(ctx.http_text(source["widget_url"].format(page=n)))
        except netutil.FetchError:
            if n == 1:
                raise
            break
        pages += 1
        raw.extend(items)
        if n >= total_pages:
            break
    return raw, pages, total_pages


def _in_bbox(lat, lng, bbox):
    try:
        return bbox["south"] <= float(lat) <= bbox["north"] and bbox["west"] <= float(lng) <= bbox["east"]
    except (TypeError, ValueError):
        return False


def fetch_churchdesk_events(source, ctx):
    today = ctx.now.date().isoformat()
    raw, pages, total_pages = _churchdesk_pages(source, ctx)
    out, abgesagt = [], 0
    for it in raw:
        if not it.get("startDate"):
            continue
        if it.get("cancelledAt"):
            abgesagt += 1
            continue
        tag, zeit = _berlin_local(it["startDate"])
        if tag < today:
            continue
        loc = it.get("locationObj") or {}
        lat, lng = loc.get("latitude"), loc.get("longitude")
        # Koordinaten stammen aus der Terminverwaltung; nur Orte in Frohnau werden gesetzt, fremde Orte (z. B. Hermsdorf) bleiben ohne Pin.
        am_ort = _in_bbox(lat, lng, ctx.bbox)
        zeit_txt = "%s Uhr" % zeit if not it.get("allDay") else ""
        name = (it.get("locationName") or "").strip()
        res = ", ".join(r.get("name", "") for r in (it.get("resources") or []) if r.get("name"))
        info = " · ".join(x for x in (name or res, it.get("contributor") or "", it.get("price") or "") if x)
        row = {
            "uid": "churchdesk:%s" % it["id"], "titel": (it.get("title") or "").strip(),
            "text": info, "url": it.get("url") or source.get("url"),
            "datum": ctx.now_iso(), "termine": [tag], "termin_zeit": zeit_txt or None, "ort": None,
        }
        if am_ort:
            row["lat"], row["lng"] = float(lat), float(lng)
            row["ort"] = loc.get("address") or None
        out.append(row)
    out.sort(key=lambda i: (i["termine"][0], i.get("termin_zeit") or ""))
    out = out[: source.get("max_items", 40)]
    stats = {"gefunden": len(raw), "relevant": len(out), "seiten": pages, "seiten_gesamt": total_pages, "abgesagt": abgesagt}
    if out:
        stats["zeitraum"] = out[0]["termine"][0] + " bis " + out[-1]["termine"][0]
    return out, stats


def fetch_churchdesk_blog(source, ctx):
    """Nachrichten (Blog-Widget) einer Gemeinde: Titel, Anfangstext, Datum, Link."""
    raw, pages, total_pages = _churchdesk_pages(source, ctx)
    out = []
    for it in raw:
        if not it.get("title") or not it.get("publishDate"):
            continue
        summary = re.sub(r"\s*\.\.\.\s*$", "", (it.get("summary") or "").strip())
        out.append({"uid": "churchdesk-blog:%s" % it["id"], "titel": it["title"].strip(), "text": summary,
                    "url": it.get("url") or source.get("url"), "datum": it["publishDate"][:19] + "+00:00"})
    out = out[: source.get("max_items", 20)]
    stats = {"gefunden": len(raw), "relevant": len(out), "seiten": pages, "seiten_gesamt": total_pages}
    if out:
        stats["zeitraum"] = min(o["datum"] for o in out)[:10] + " bis " + max(o["datum"] for o in out)[:10]
    return out, stats


# --------------------------------------------------------------------------- Jahresprogramm (z. B. Das Buddhistische Haus)
_DBH_DATE_RE = re.compile(
    r"^(?:[A-Za-zÄÖÜäöüß]+\s+)?"                      # evtl. Monatsname davor ("Mai 8.05.")
    r"(?P<d1>\d{1,2})\.(?:(?P<m1>\d{1,2})\.?(?P<y1>\d{2,4})?)?"
    r"(?:\s*[-–+]\s*(?P<d2>\d{1,2})\.(?P<m2>\d{1,2})\.?(?P<y2>\d{2,4})?)?"
    r"(?!\d)\s*(?P<rest>.*)$")


def _jahr(value):
    year = int(value)
    return year + 2000 if year < 100 else year


def parse_jahresprogramm(html_src, today):
    """Liest eine Jahresübersicht mit Zeilen wie '28.02.  Titel', '12.-17.05.  Titel', '29.07-08.08.  Titel'.
    -> [{'titel','start','ende'}] (nur Einträge, die heute noch nicht vorbei sind)."""
    text = html_to_text(html_src)
    m = re.search(r"Jahresprogramm\s+(20\d\d)", text)
    page_year = int(m.group(1)) if m else today.year
    out = []
    for line in text.split("\n"):
        m = _DBH_DATE_RE.match(line.strip())
        if not m:
            continue
        titel = re.sub(r"^[\s:–-]+|[\s*]+$", "", m.group("rest"))
        if len(titel) < 4:
            continue
        d1, m1, m2, d2 = int(m.group("d1")), m.group("m1"), m.group("m2"), m.group("d2")
        month_start = int(m1) if m1 else (int(m2) if m2 else None)
        if month_start is None:
            continue
        try:
            start = date(_jahr(m.group("y1")) if m.group("y1") else page_year, month_start, d1)
            ende = start
            if d2:
                end_month = int(m2)
                y2 = _jahr(m.group("y2")) if m.group("y2") else start.year
                ende = date(y2, end_month, int(d2))
                if ende < start and not m.group("y2"):
                    ende = date(y2 + 1, end_month, int(d2))
        except ValueError:
            continue
        if ende < today or ende < start:
            continue
        out.append({"titel": titel, "start": start, "ende": ende})
    return out


def parse_hinweis_banner(html_src):
    m = re.search(r'class="messageck_title">(.*?)</div>', html_src or "", re.S)
    return re.sub(r"\s+", " ", html_to_text(m.group(1))).strip() if m else ""


def fetch_jahresprogramm(source, ctx):
    today = ctx.now.date()
    events, errors = [], []
    for url in source["listing_urls"]:
        try:
            page = ctx.http_text(url)
        except netutil.FetchError as exc:
            errors.append(exc)
            continue
        for e in parse_jahresprogramm(page, today):
            e["url"] = url
            events.append(e)
    if errors and len(errors) == len(source["listing_urls"]):
        raise errors[0]
    items, seen = [], set()
    for e in sorted(events, key=lambda x: (x["start"], x["titel"])):
        key = (e["start"], e["titel"].lower())
        if key in seen or len(items) >= source.get("max_items", 40):
            continue
        seen.add(key)
        tage = sorted({e["start"], e["ende"]})
        place = source.get("ort_name") or ""
        info = "mehrtägig bis %s" % e["ende"].strftime("%d.%m.%Y") if e["ende"] > e["start"] else ""
        items.append({
            "uid": "jahresprogramm:%s:%s:%s" % (source["id"], e["start"].isoformat(), hashlib.md5(e["titel"].encode("utf-8")).hexdigest()[:8]),
            "titel": e["titel"], "text": " · ".join(x for x in (place, info) if x), "url": e["url"],
            "datum": ctx.now_iso(), "termine": [d.isoformat() for d in tage], "ort": None,
        })
    banner_seiten = 0
    if source.get("banner_url"):
        try:
            hinweis = parse_hinweis_banner(ctx.http_text(source["banner_url"]))
            banner_seiten = 1
        except netutil.FetchError:
            hinweis = ""
        if hinweis:
            has_date = re.search(r"\d{1,2}\.\s?\d{1,2}\.\s?20\d\d", hinweis)
            if not has_date or textutil.find_event_dates(hinweis, today):  # abgelaufene Hinweise nicht zeigen
                items.append({"uid": "hinweis:%s:%s" % (source["id"], hashlib.md5(hinweis.encode("utf-8")).hexdigest()[:10]),
                              "titel": hinweis, "text": source.get("ort_name") or "", "url": source["banner_url"],
                              "datum": ctx.now_iso(), "termine": []})
    stats = {"gefunden": len(events), "relevant": len(items), "hinweis_geprueft": banner_seiten}
    if items and items[0].get("termine"):
        stats["zeitraum"] = items[0]["termine"][0] + " bis " + max(i["termine"][-1] for i in items if i.get("termine"))
    return items, stats


# --------------------------------------------------------------------------- Schulkalender (öffentliches JSON, z. B. Evangelische Schule Frohnau)
def parse_schulkalender(data, today, include, exclude, ok_orte=("", "schule")):
    """-> [{'id','titel','start','ende','zeit','kommentar'}] für öffentlich interessante Termine ab heute.
    include/exclude: Listen von Regeln (ohne Beachtung der Groß-/Kleinschreibung). Termine an anderen Orten fallen weg."""
    inc = [re.compile(x, re.IGNORECASE) for x in include]
    exc = [re.compile(x, re.IGNORECASE) for x in exclude]
    out = []
    for e in data if isinstance(data, list) else []:
        titel = re.sub(r"\s+", " ", e.get("title") or "").strip()
        props = e.get("extendedProps") or {}
        if not titel or not inc or not any(r.search(titel) for r in inc) or any(r.search(titel) for r in exc):
            continue
        if (props.get("ort") or "").strip().lower() not in ok_orte:
            continue
        try:
            start = datetime.strptime(e["start"][:19], "%Y-%m-%d %H:%M:%S")
            ende = datetime.strptime(e["end"][:19], "%Y-%m-%d %H:%M:%S")
        except (KeyError, ValueError, TypeError):
            continue
        all_day = bool(e.get("allDay"))
        last_day = (ende - timedelta(days=1)).date() if all_day else ende.date()  # bei ganztägigen Terminen ist das Ende exklusiv
        if last_day < start.date():
            last_day = start.date()
        if last_day < today:
            continue
        out.append({"id": e.get("id"), "titel": titel, "start": start.date(), "ende": last_day,
                    "zeit": None if all_day else start.strftime("%H:%M Uhr"),
                    "kommentar": (props.get("kommentar") or "").strip()})
    return out


def fetch_schulkalender(source, ctx):
    data = ctx.http_json(source["json_url"])
    if not isinstance(data, list):
        raise netutil.FetchError("Schulkalender: unerwartetes Datenformat")
    events = parse_schulkalender(data, ctx.now.date(), source.get("include", []), source.get("exclude", []))
    items = []
    for e in sorted(events, key=lambda x: (x["start"], x["titel"]))[: source.get("max_items", 30)]:
        tage = sorted({e["start"], e["ende"]})
        info = ["mehrtägig bis %s" % e["ende"].strftime("%d.%m.%Y")] if e["ende"] > e["start"] else []
        if e["kommentar"]:
            info.append(e["kommentar"])
        items.append({
            "uid": "schulkalender:%s:%s:%s" % (source["id"], e["id"], e["start"].isoformat()), "titel": e["titel"],
            "text": " · ".join(x for x in [source.get("ort_name") or ""] + info if x), "url": source.get("url"),
            "datum": ctx.now_iso(), "termine": [d.isoformat() for d in tage], "termin_zeit": e["zeit"], "ort": None,
        })
    stats = {"gefunden": len(data), "relevant": len(items)}
    if items:
        stats["zeitraum"] = items[0]["termine"][0] + " bis " + max(i["termine"][-1] for i in items)
    return items, stats


# --------------------------------------------------------------------------- Störungen an einer Haltestelle (VBB-Abfahrten, transport.rest)
def _vbb_clean(text):
    return re.sub(r"\s+", " ", html_to_text(text or "")).strip()


def _fahrten(deps, limit=5):
    """'22:00 Uhr Richtung Wannsee, 22:20 Uhr ...' – planmäßige Zeiten der betroffenen Fahrten, der Reihe nach."""
    out = []
    for d in sorted(deps, key=lambda x: x.get("plannedWhen") or x.get("when") or ""):
        zeit = (d.get("plannedWhen") or d.get("when") or "")[11:16]
        ziel = re.sub(r"^S\+?U? |\s*\(Berlin\)| Bhf\b", "", d.get("direction") or "").strip()
        text = " ".join(x for x in (zeit and zeit + " Uhr", ziel and "Richtung " + ziel) if x)
        if text and text not in out:
            out.append(text)
    return ", ".join(out[:limit]) + (" und %d weitere" % (len(out) - limit) if len(out) > limit else ""), len(out)


def _letzte_fahrt(deps):
    """Zeitpunkt der letzten betroffenen Fahrt (UTC). Danach ist die Meldung erledigt, die App blendet sie dann aus."""
    zeiten = []
    for d in deps:
        try:
            zeiten.append(datetime.fromisoformat(d.get("when") or d.get("plannedWhen") or "").astimezone(timezone.utc))
        except (TypeError, ValueError):
            pass
    return max(zeiten).strftime("%Y-%m-%dT%H:%M:%SZ") if zeiten else None


def parse_vbb_stoerungen(data, source, now_iso):
    """Aus einer Abfahrtsliste: amtliche Warnungen (remarks), Ausfälle und größere Verspätungen -> Meldungen."""
    deps = data.get("departures") if isinstance(data, dict) else data
    if not isinstance(deps, list):
        raise netutil.FetchError("VBB-Abfahrten: unerwartetes Datenformat")
    place = source.get("ort_name") or ""
    items, notes = [], {}
    for d in deps:
        line = ((d.get("line") or {}).get("name") or "").strip()
        for r in d.get("remarks") or []:
            if not isinstance(r, dict) or r.get("type") not in ("warning", "status"):
                continue
            summary, text = _vbb_clean(r.get("summary")), _vbb_clean(r.get("text"))
            if not (summary or text):
                continue
            key = (summary or text)[:200]
            entry = notes.setdefault(key, {"summary": summary, "text": text, "lines": [], "until": r.get("validUntil"), "deps": []})
            entry["deps"].append(d)
            if line and line not in entry["lines"]:
                entry["lines"].append(line)
    cancelled = [d for d in deps if d.get("cancelled")]
    viele_ausfaelle = len(cancelled) >= int(source.get("min_ausfaelle", 2))
    for key, n in notes.items():
        nackt = not (n["summary"] and n["text"] and n["text"] != n["summary"]) and len(key) < 60  # nur "Halt entfällt", ohne Erklärung
        if nackt and viele_ausfaelle and re.search(r"fällt aus|fahrtausfall", key, re.IGNORECASE) and all(d.get("cancelled") for d in n["deps"]):
            continue  # steht schon in der Sammelmeldung zu den Ausfällen
        titel = n["summary"] or (n["text"][:90] + ("…" if len(n["text"]) > 90 else ""))
        body = " · ".join(x for x in [place, ("Linien " + ", ".join(sorted(n["lines"]))) if n["lines"] else "",
                                       n["text"] if n["text"] and n["text"] != titel else ""] if x)
        if nackt:
            fahrten, anzahl = _fahrten(n["deps"])
            linien = ", ".join(sorted(n["lines"]))
            if linien and not titel.startswith(linien):
                titel = "%s: %s" % (linien, titel)
            if anzahl == 1:
                titel += " – " + fahrten
            elif anzahl:
                titel += " (%d Fahrten)" % anzahl
                body += " · Betroffen: " + fahrten
        item = {"uid": "vbb:%s:%s" % (source["id"], hashlib.md5(key.encode("utf-8")).hexdigest()[:12]),
                "titel": titel, "text": body, "url": source.get("url"), "datum": now_iso, "termine": []}
        if nackt:
            item["fahrt_bis"] = _letzte_fahrt(n["deps"])
        if n["until"]:
            try:
                item["gueltig_bis"] = _to_utc_iso(n["until"])
            except Exception:  # noqa: BLE001
                pass
        items.append(item)
    if viele_ausfaelle:
        lines = sorted({((d.get("line") or {}).get("name") or "?") for d in cancelled})
        items.append({"uid": "vbb:%s:ausfall" % source["id"], "titel": "%d Abfahrten fallen aus (%s)" % (len(cancelled), ", ".join(lines)),
                      "text": " · ".join(x for x in [place, _fahrten(cancelled)[0], "Stand der Echtzeitdaten des VBB"] if x),
                      "url": source.get("url"), "datum": now_iso, "termine": [], "fahrt_bis": _letzte_fahrt(cancelled)})
    late = [d for d in deps if isinstance(d.get("delay"), (int, float)) and d["delay"] >= 600 and not d.get("cancelled")]
    if len(late) >= int(source.get("min_verspaetungen", 3)):
        lines = sorted({((d.get("line") or {}).get("name") or "?") for d in late})
        items.append({"uid": "vbb:%s:verspaetung" % source["id"], "titel": "Verspätungen über 10 Minuten (%s)" % ", ".join(lines),
                      "text": " · ".join(x for x in [place, "%d Abfahrten betroffen: %s" % (len(late), _fahrten(late)[0]), "Stand der Echtzeitdaten des VBB"] if x),
                      "url": source.get("url"), "datum": now_iso, "termine": [], "fahrt_bis": _letzte_fahrt(late)})
    return items, len(deps)


def fetch_vbb_stoerungen(source, ctx):
    errors = []
    for url in source["api_urls"]:
        try:
            data = ctx.http_json(url)
            items, n = parse_vbb_stoerungen(data, source, ctx.now_iso())
        except netutil.FetchError as exc:
            errors.append("%s: %s" % (urlparse(url).netloc, exc))
            continue
        return items, {"gefunden": n, "relevant": len(items), "dienst": urlparse(url).netloc}
    raise netutil.FetchError(" · ".join(errors)[:280])


# --------------------------------------------------------------------------- Feste Orte aus OpenStreetMap (Apotheken, Ladesäulen)
_OSM_TAGE = [("Mo", "Mo"), ("Tu", "Di"), ("We", "Mi"), ("Th", "Do"), ("Fr", "Fr"), ("Sa", "Sa"), ("Su", "So")]


def osm_zeiten(value):
    """'Mo-Fr 08:30-18:30; Sa 08:30-14:00; PH off' -> 'Mo–Fr 8:30–18:30, Sa 8:30–14:00'"""
    value = (value or "").strip()
    if value == "24/7":
        return "rund um die Uhr"
    teile = [t.strip() for t in value.split(";")]
    text = ", ".join(t for t in teile if t and not re.match(r"^(?:PH|SH)\b", t))
    for en, de in _OSM_TAGE:
        text = re.sub(r"\b%s\b" % en, de, text)
    text = re.sub(r"\b0(\d:\d\d)", r"\1", text)
    return re.sub(r"\s*-\s*", "–", text).replace(" off", " geschlossen")


def _osm_tel(value):
    value = (value or "").split(";")[0].strip()
    m = re.match(r"^\+49[\s-]*\(?0?\)?[\s-]*(30|33056)[\s/-]*(.+)$", value)  # Berlin, Glienicke/Nordbahn
    return "0%s %s" % (m.group(1), re.sub(r"[\s/-]", "", m.group(2))) if m else value


def _osm_leistung(tags):
    teile = []
    for key, name in (("type2_combo", "CCS"), ("chademo", "CHAdeMO"), ("type2", "Typ 2"), ("type2_cable", "Typ 2 mit Kabel")):
        if tags.get("socket:%s" % key) in (None, "no", "0"):
            continue
        watt = re.search(r"(\d+(?:[.,]\d+)?)\s*(kW|W)?", tags.get("socket:%s:output" % key) or "", re.IGNORECASE)
        if watt:
            zahl = float(watt.group(1).replace(",", "."))
            if (watt.group(2) or "").lower() == "w":
                zahl /= 1000
            teile.append("%s kW (%s)" % (("%.1f" % zahl).rstrip("0").rstrip(".").replace(".", ","), name))
        else:
            teile.append(name)
    return ", ".join(teile)


def _osm_web(tags):
    web = tags.get("website") or tags.get("contact:website") or tags.get("operator:website") or ""
    return web if re.match(r"^https?://", web) else ("https://" + web if web else "")


def parse_osm_orte(data, config, orte):
    """Overpass-Antwort -> {'apotheken': [...], 'laden': [...]} im Format von docs/data/orte.json"""
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        raise netutil.FetchError("OpenStreetMap: unerwartetes Datenformat")
    if data.get("remark"):  # Overpass meldet Abbrüche mit Status 200 und unvollständigen Daten
        raise netutil.FetchError("OpenStreetMap: %s" % str(data["remark"])[:150])
    out = {"apotheken": [], "laden": []}
    for e in data["elements"]:
        tags, mitte = e.get("tags") or {}, e.get("center") or e
        lat, lng = mitte.get("lat"), mitte.get("lon")
        if lat is None or lng is None:
            continue
        hier = [o for o in orte if geo._abstand_m(lat, lng, config[o]["grenze"]) <= 40]  # 40 m: Grenze ist vereinfacht
        if not hier:
            continue
        lat, lng = round(lat, 7), round(lng, 7)
        adresse = " ".join(x for x in (tags.get("addr:street"), tags.get("addr:housenumber")) if x)
        if tags.get("amenity") == "pharmacy" and tags.get("name"):
            out["apotheken"].append({
                "name": tags["name"], "adresse": adresse, "orte": hier, "lat": lat, "lng": lng,
                "zeiten": osm_zeiten(tags.get("opening_hours")), "tel": _osm_tel(tags.get("phone") or tags.get("contact:phone")),
                "web": _osm_web(tags)})
        elif tags.get("amenity") == "charging_station" and tags.get("access") not in ("private", "no"):
            anbieter = tags.get("operator") or tags.get("brand") or tags.get("network") or "Anbieter unbekannt"
            if "ubitricity" in anbieter.lower():
                anbieter = "ubitricity"
            punkte = re.match(r"\d+", tags.get("capacity") or "")
            out["laden"].append({
                "anbieter": anbieter, "adresse": adresse, "orte": hier, "lat": lat, "lng": lng,
                "punkte": int(punkte.group(0)) if punkte else None, "leistung": _osm_leistung(tags),
                "zeiten": osm_zeiten(tags.get("opening_hours")),
                "preis": tags.get("charge") or "Preis je kWh beim Anbieter bzw. in der App",
                "web": _osm_web(tags) or ("https://www.ubitricity.com/" if anbieter == "ubitricity" else "")})
    for liste in out.values():
        liste.sort(key=lambda a: (a.get("name") or a["anbieter"], a["lat"], a["lng"]))
    return out


def fetch_osm_orte(source, ctx):
    orte = ctx.source_orte(source)
    abfragen = []
    for o in orte:
        b = ctx.config[o]["bbox"]
        for art in ("pharmacy", "charging_station"):
            abfragen.append('nwr["amenity"="%s"](%s,%s,%s,%s);' % (art, b["south"], b["west"], b["north"], b["east"]))
    query = "[out:json][timeout:15];(%s);out center tags;" % "".join(abfragen)
    errors = []
    for base in source["api_urls"]:
        try:
            data = ctx.http_json(base + "?" + urlencode({"data": query}))
            gefunden = parse_osm_orte(data, ctx.config, orte)
        except netutil.FetchError as exc:
            errors.append("%s: %s" % (urlparse(base).netloc, str(exc).split(" (http")[0]))
            continue
        n = len(gefunden["apotheken"]) + len(gefunden["laden"])
        if not n:
            errors.append("%s: keine Orte gefunden" % urlparse(base).netloc)
            continue
        ctx.feste_orte = gefunden  # wird vom Hauptlauf nach docs/data/orte_osm.json geschrieben
        return [], {"gefunden": len(data["elements"]), "relevant": n, "apotheken": len(gefunden["apotheken"]),
                    "ladesaeulen": len(gefunden["laden"]), "dienst": urlparse(base).netloc}
    raise netutil.FetchError(" · ".join(errors)[:280])


# --------------------------------------------------------------------------- Haltestellen für die Karte
UMKREIS_M = 900


def haltestellen_raster(config, orte):
    """Abfragepunkte im Abstand von gut einem Kilometer, die mit UMKREIS_M alle Orte lückenlos abdecken."""
    d_lat, d_lng = 0.010, 0.0165
    punkte = set()
    for o in orte:
        b = config[o]["bbox"]
        for i in range(int(b["south"] / d_lat), int(b["north"] / d_lat) + 2):
            for j in range(int(b["west"] / d_lng), int(b["east"] / d_lng) + 2):
                p = (round(i * d_lat, 4), round(j * d_lng, 4))
                if geo._abstand_m(p[0], p[1], config[o]["grenze"]) <= UMKREIS_M:
                    punkte.add(p)
    return sorted(punkte)


def parse_haltestellen(data, config, orte):
    """Antwort von /locations/nearby -> {Stationsnummer: Haltestelle}, beide Straßenseiten zusammengefasst."""
    if not isinstance(data, list):
        raise netutil.FetchError("Haltestellen: unerwartetes Datenformat")
    out = {}
    for e in data:
        station = e.get("station") or e
        lage = station.get("location") or e.get("location") or {}
        lat, lng, name, nr = lage.get("latitude"), lage.get("longitude"), station.get("name") or e.get("name"), str(station.get("id") or "")
        if lat is None or lng is None or not name or not re.match(r"^\d+$", nr):
            continue
        hier = [o for o in orte if geo._abstand_m(lat, lng, config[o]["grenze"]) <= 100]  # Haltestellen an Grenzstraßen zählen für beide Seiten
        if not hier:
            continue
        linien = {str(l.get("name")) for l in (e.get("lines") or []) + (station.get("lines") or []) if l.get("name")}
        bahn = bool((station.get("products") or e.get("products") or {}).get("suburban"))
        name = re.sub(r"^[^,]*/Nordbahn,\s*|\s*\(Berlin\)$", "", name.strip())
        out[nr] = {"id": nr, "name": name, "lat": round(lat, 6), "lng": round(lng, 6), "orte": hier, "bahn": bahn, "linien": sorted(linien, key=_linie_key)}
    return out


def _linie_key(name):
    m = re.match(r"^(\D*)(\d*)", name)
    return ({"S": 0, "": 1}.get(m.group(1), 2), int(m.group(2) or 0), name)


def fetch_haltestellen(source, ctx):
    orte = ctx.source_orte(source)
    errors = []
    for base in source["api_urls"]:
        gefunden = {}
        try:
            for lat, lng in haltestellen_raster(ctx.config, orte):
                url = "%s/locations/nearby?%s" % (base, urlencode({
                    "latitude": lat, "longitude": lng, "distance": UMKREIS_M, "results": 60, "poi": "false", "stops": "true", "linesOfStops": "true"}))
                for nr, h in parse_haltestellen(ctx.http_json(url), ctx.config, orte).items():
                    alt = gefunden.get(nr)
                    if alt:
                        h["linien"] = sorted(set(h["linien"]) | set(alt["linien"]), key=_linie_key)
                    gefunden[nr] = h
        except netutil.FetchError as exc:  # nur vollständige Listen übernehmen, die bisherige bleibt stehen
            errors.append("%s: %s" % (urlparse(base).netloc, str(exc).split(" (http")[0]))
            continue
        if any(not any(o in h["orte"] for h in gefunden.values()) for o in orte):
            errors.append("%s: nicht für jeden Ort Haltestellen gefunden" % urlparse(base).netloc)
            continue
        ctx.haltestellen = sorted(gefunden.values(), key=lambda h: (h["name"], h["id"]))  # -> docs/data/haltestellen.json
        return [], {"gefunden": len(gefunden), "relevant": len(gefunden), "dienst": urlparse(base).netloc}
    raise netutil.FetchError(" · ".join(errors)[:280])


# --------------------------------------------------------------------------- Glienicke/Nordbahn: Listen mit Links
_GENERISCH_RE = re.compile(r"^(?:weiterlesen|weiter|mehr(?: erfahren)?|vorschaubild|pressemeldung|details|bild|der link öffnet.*|textanriss.*|©.*)?[\s»›….]*$",
                           re.IGNORECASE | re.DOTALL)
_DATUMSZEILE_RE = re.compile(r"^\W*(?:Datum:\s*)?(\d{1,2}\.\d{1,2}\.\d{4})$")


def link_eintraege(html_src, href_re, ohne_titel=False):
    """Zerlegt eine Übersichtsseite an ihren Links, unabhängig vom genauen HTML-Aufbau.

    href_re: Muster mit einer Gruppe für die Kennung der Meldung. Aufeinanderfolgende Links mit derselben Kennung
    (Bild, Überschrift, 'weiterlesen') bilden einen Eintrag.
    ohne_titel=True: auch Einträge, deren Links nur Symbole sind (Titel steht dann im Text).
    -> [{'id','href','titel','vor','text'}]; vor = Text davor, text = Text ab der Überschrift bis zum nächsten Eintrag"""
    def anker(m):
        h = re.search(r"\bhref\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", m.group(0), re.IGNORECASE)
        return "\n\x01%s\x02" % ((h.group(1) or h.group(2) or "") if h else "").replace("<", "").replace(">", "")
    roh = re.sub(r"<!--.*?-->|<(script|style|noscript)\b.*?</\1\s*>", " ", html_src or "", flags=re.IGNORECASE | re.DOTALL)
    roh = re.sub(r"<a\b[^>]*>", anker, roh, flags=re.IGNORECASE)
    ganz = html_to_text(re.sub(r"</a\s*>", "\x03\n", roh, flags=re.IGNORECASE))
    pattern = re.compile(href_re)
    laeufe = []
    for m in re.finditer(r"\x01([^\x02]*)\x02([^\x01\x03]*)\x03?", ganz):
        t = pattern.search(m.group(1))
        if not t:
            continue
        link = {"start": m.start(), "ende": m.end(), "href": m.group(1).strip(), "text": re.sub(r"\s+", " ", m.group(2)).strip()}
        if laeufe and laeufe[-1]["id"] == t.group(1):
            laeufe[-1]["links"].append(link)
        else:
            laeufe.append({"id": t.group(1), "links": [link]})

    def sauber(s):
        s = re.sub(r"\x01javascript:[^\x02]*\x02[^\x01\x03]*\x03", "", s)  # Bildvergrößerung u. Ä.
        s = re.sub(r"\x01[^\x02]*\x02|\x03", "", s)
        return "\n".join(z.strip() for z in s.split("\n") if z.strip())
    out = []
    for i, lauf in enumerate(laeufe):
        titel = next((x for x in lauf["links"] if not _GENERISCH_RE.match(x["text"])), None)
        if not titel and ohne_titel:
            titel = lauf["links"][0]
        if not titel:
            continue
        ende = laeufe[i + 1]["links"][0]["start"] if i + 1 < len(laeufe) else len(ganz)
        davor = laeufe[i - 1]["links"][-1]["ende"] if i else 0
        out.append({"id": lauf["id"], "href": titel["href"], "titel": titel["text"],
                    "vor": sauber(ganz[davor:titel["start"]]), "text": sauber(ganz[titel["ende"]:ende])})
    return out


def _letzte_datumszeile(text):
    tage = [m.group(1) for m in (_DATUMSZEILE_RE.match(z) for z in text.split("\n")) if m]
    return dmy_to_iso(tage[-1]) if tage else None


def parse_nolis_liste(html_src, base_url):
    """Meldungsübersicht einer Gemeinde im NOLIS-Portal: Datum, Rubrik, Überschrift, Anreißer."""
    out = []
    for e in link_eintraege(html_src, r"/portal/meldungen/[^?#\"]*?-(\d{6,})-\d+\.html"):
        zeilen = []
        for z in e["text"].split("\n"):
            if _DATUMSZEILE_RE.match(z) or re.match(r"^(?:Seite \d+ von|Einträge \d+)", z):
                break  # hier beginnt der nächste Eintrag bzw. die Blätterleiste
            if not _GENERISCH_RE.match(z) and "©" not in z:
                zeilen.append(z)
        if e["id"] not in [x["id"] for x in out]:
            out.append({"id": e["id"], "titel": e["titel"], "datum": _letzte_datumszeile(e["vor"]),
                        "url": urljoin(base_url, e["href"]).split("?")[0].split("#")[0], "text": "\n".join(zeilen)[:1500]})
    return out


def parse_nolis_meldung(html_src, titel):
    """Text einer einzelnen Meldung oder None. Der Text endet mit der Zeile 'Meldung vom TT.MM.JJJJ'."""
    zeilen = html_to_text(html_src).split("\n")
    ende = next((i for i, z in enumerate(zeilen) if re.match(r"^Meldung vom \d{1,2}\.\d{1,2}\.\d{4}", z)), None)
    if ende is None:
        return None
    anfang = max((i for i in range(ende) if textutil.fold(zeilen[i]) == textutil.fold(titel)), default=None)
    if anfang is None:
        return None
    return "\n".join(z for z in zeilen[anfang + 1:ende] if "©" not in z)[:3500] or None


def fetch_nolis(source, ctx):
    """Gemeindeportal: neue Meldungen mit vollem Text; ist die Einzelseite nicht lesbar, bleibt es beim Anreißer."""
    grenze = (ctx.now - timedelta(days=ctx.config.get("retention_days", 120))).strftime("%Y-%m-%d")
    merker = "vollstaendig:%s" % source["id"]
    schon_voll = (ctx.seen.get(merker) or {}).get("kw") == ctx.kw_for(source)  # sonst alle Seiten bis zum Ende lesen
    liste, seiten = [], 0
    for page_no in range(1, int(source.get("max_pages", 8)) + 1):
        url = source["listing_url"] + ("" if page_no == 1 else "&p0=%d" % page_no)
        try:
            auf_seite = parse_nolis_liste(ctx.http_text(url), url)
        except netutil.FetchError:
            if page_no == 1:
                raise
            break
        seiten += 1
        neu = [e for e in auf_seite if e["url"] not in [x["url"] for x in liste]]
        liste += neu
        # Weiter hinten steht nur Älteres: aufhören, sobald alles bekannt oder zu alt ist
        if not neu or all((e["datum"] or "9") < grenze for e in neu) or (schon_voll and all(ctx.is_known(e["url"], source) for e in neu)):
            break
    if not liste:
        raise netutil.FetchError("keine Meldungen auf der Übersichtsseite erkannt")
    stats = {"seiten": seiten, "gefunden": len(liste), "geladen": 0, "relevant": 0}
    items, offen = [], 0
    for e in liste:
        if (e["datum"] or "9") < grenze:
            continue
        stats["relevant"] += 1
        if ctx.is_known(e["url"], source):
            continue
        versuche = (ctx.seen.get(e["url"]) or {}).get("versuche", 0) + 1
        body = None
        if ctx.fetched_articles < ctx.max_new:
            ctx.fetched_articles += 1
            stats["geladen"] += 1
            try:
                body = parse_nolis_meldung(ctx.http_text(e["url"]), e["titel"])
            except netutil.FetchError:
                pass
            # Ohne Volltext bleibt die Meldung bis zum dritten Versuch offen (abweichende Kennung)
            ctx.seen[e["url"]] = {"relevant": True, "t": ctx.now_iso(), "versuche": versuche,
                                  "kw": ctx.kw_for(source) if body or versuche >= 3 else "offen"}
        if not ctx.is_known(e["url"], source):
            offen += 1
        items.append({"uid": e["url"], "titel": e["titel"], "text": body or e["text"] or e["titel"], "url": e["url"],
                      "datum": e["datum"] or ctx.now.strftime("%Y-%m-%d")})
    stats["offen"] = offen
    if offen:
        ctx.seen.pop(merker, None)
    else:
        ctx.seen[merker] = {"relevant": False, "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
    return items, stats


def parse_nolis_termine(html_src, base_url):
    """Veranstaltungskalender im NOLIS-Portal: je Eintrag Symbol-Links, Titel, 'Do., 31.12.2026, 10:30 - 13:00 Uhr'."""
    out = []
    for e in link_eintraege(html_src, r"/veranstaltungen/[^?#\"]*?-(\d{6,})-\d+\.html", ohne_titel=True):
        zeilen = [z for z in e["text"].split("\n") if not re.match(r"^(?:iCalendar|Detailinformationen|aufklappen|zuklappen)$", z, re.IGNORECASE)]
        d = next((i for i, z in enumerate(zeilen) if DATE_DMY.search(z)), None)
        if d is None:
            continue
        titel = next((z for z in zeilen[:d] if len(z) > 3), "") or (e["titel"] if not _GENERISCH_RE.match(e["titel"]) else "")
        tage = [dmy_to_iso(".".join(t)) for t in DATE_DMY.findall(zeilen[d])]
        zeit = re.search(r"(\d{1,2}:\d{2})(?:\s*[-–]\s*(\d{1,2}:\d{2}))?\s*Uhr", zeilen[d])
        ort = re.search(r"([^\n,:]+ \d+[a-z]?),?\s*\n?16548", "\n".join(zeilen[d + 1:]))
        if titel and tage[-1]:
            out.append({"id": e["id"], "titel": titel, "url": urljoin(base_url, e["href"]).split("?")[0], "tag": tage[0] or tage[-1], "ende": tage[-1],
                        "laeuft": bool(re.search(r"\bbis\b", zeilen[d])), "zeit": "–".join(x for x in zeit.groups() if x) if zeit else None,
                        "ort": ort.group(1).strip() if ort else ""})
    return out


def fetch_nolis_termine(source, ctx):
    heute, events, errors = ctx.now.strftime("%Y-%m-%d"), [], []
    for url in source["listing_urls"]:
        try:
            events += parse_nolis_termine(ctx.http_text(url), url)
        except netutil.FetchError as exc:
            errors.append(exc)
    if errors and not events:
        raise errors[0]
    if not events:
        raise netutil.FetchError("keine Veranstaltungen auf der Seite erkannt")
    items, ausgeblendet = {}, 0
    for e in events:
        if e["ende"] < heute:
            continue
        if source.get("ausschliessen") and re.search(source["ausschliessen"], e["titel"], re.IGNORECASE):
            ausgeblendet += 1
            continue
        bis = "läuft bis %s" % ".".join(reversed(e["ende"].split("-"))) if e["laeuft"] else ""
        items["%s:%s" % (e["id"], e["tag"])] = {
            "uid": "termin:%s:%s" % (e["id"], e["tag"]), "titel": e["titel"], "url": e["url"], "datum": ctx.now_iso(),
            "text": " · ".join(x for x in (e["ort"], e["zeit"] and e["zeit"] + " Uhr", bis, "Veranstaltungskalender der Gemeinde") if x),
            "termine": [max(heute, e["tag"]) if not e["laeuft"] else e["ende"]], "termin_zeit": e["zeit"]}
    return list(items.values()), {"gefunden": len(events), "relevant": len(items), "ausgeblendet": ausgeblendet}


# --------------------------------------------------------------------------- Polizei Brandenburg
def parse_polizei_bb_liste(html_src, base_url):
    """-> [{'id','url','titel','datum','ort','kreis'}]; je Eintrag 'TT.MM.JJJJ, Titel' und darunter '(Ort - Landkreis)'."""
    out = []
    for e in link_eintraege(html_src, r"/pressemeldung/[^/?#]+/(\d+)"):
        tage = DATE_DMY.findall(e["vor"])
        klammer = re.search(r"\(\s*(.+?)\s+-\s+(.+?)\s*\)\s*(?:\n|$)", re.sub(r"\s*\n\s*(?=-\s)", " ", e["text"].replace("(\n", "(")) + "\n", re.DOTALL)
        out.append({"id": int(e["id"]), "url": urljoin(base_url, e["href"]).split("?")[0].split("#")[0], "titel": e["titel"],
                    "datum": dmy_to_iso(".".join(tage[-1])) if tage else None,
                    "ort": re.sub(r"\s+", " ", klammer.group(1)) if klammer else "", "kreis": re.sub(r"\s+", " ", klammer.group(2)) if klammer else ""})
    return out


def parse_polizei_bb_meldung(html_src):
    """-> {'titel','ort','datum','text'} oder None, wenn die Seite keine Meldung ist (z. B. eine Schutzabfrage)."""
    for m in re.finditer(r"<h1\b[^>]*>(.*?)</h1>", html_src or "", re.IGNORECASE | re.DOTALL):
        titel = re.sub(r"\s+", " ", html_to_text(m.group(1))).strip()
        rest = html_to_text(html_src[m.end():])
        d = re.search(r"Datum:?\s*(\d{1,2}\.\d{1,2}\.\d{4})", rest)
        if not titel or not d or re.search(r"<h1\b", html_src[m.end():html_src.find(d.group(1), m.end())], re.IGNORECASE):
            continue  # Kopfzeile der Seite: die Überschrift der Meldung kommt erst noch
        text = re.split(r"\n(?:Verantwortlich:?|Das könnte Sie auch interessieren)", rest[d.end():])[0].strip()
        kopf = re.split(r"\n?Kategorie", rest[:d.start()])[0]
        return {"titel": titel, "ort": re.sub(r"\s+", " ", kopf).strip(), "datum": dmy_to_iso(d.group(1)), "text": text[:3500]}
    return None


def fetch_polizei_bb(source, ctx):
    """Landesweite Liste ohne nutzbaren Ortsfilter: gelesen wird bis zur zuletzt gesehenen Meldungsnummer.
    Einzeln geladen werden nur Meldungen aus dem Ort selbst und aus dem Landkreis (manche stehen unter dem Nachbarort)."""
    merker = "stand:%s" % source["id"]
    stand = ctx.seen.get(merker) or {}
    letzte, offen = int(stand.get("letzte", 0)), dict(stand.get("offen") or {})
    if stand.get("kw") != ctx.kw_for(source):  # erster Lauf: bekannte ältere Meldungen aus der Konfiguration nachholen
        offen.update({u: 0 for u in source.get("start_urls", [])})
    gefunden, seiten, luecke = [], 0, True
    for page_no in range(1, int(source.get("max_pages", 25)) + 1):
        url = source["listing_url"] + ("" if page_no == 1 else "/%d" % page_no)
        try:
            auf_seite = parse_polizei_bb_liste(ctx.http_text(url), url)
        except netutil.FetchError:
            if page_no == 1:
                raise
            break
        if not auf_seite:
            if page_no == 1:
                raise netutil.FetchError("keine Meldungen erkannt – die Polizeiseite zeigt vermutlich eine Schutzabfrage oder wurde umgebaut")
            break
        seiten += 1
        gefunden += [e for e in auf_seite if e["id"] > letzte and e["id"] not in [x["id"] for x in gefunden]]
        if all(e["id"] <= letzte for e in auf_seite):
            luecke = False
            break
    ort, kreis = source["ort"].lower(), source["kreis"].lower()
    for e in gefunden:
        if ort in e["ort"].lower() or kreis in e["kreis"].lower():
            offen.setdefault(e["url"], 0)
    stats = {"seiten": seiten, "gefunden": len(gefunden), "geladen": 0, "relevant": 0, "luecke": bool(luecke and letzte)}
    items = []
    for url in list(offen):
        if ctx.fetched_articles >= ctx.max_new:
            break
        ctx.fetched_articles += 1
        stats["geladen"] += 1
        try:
            art = parse_polizei_bb_meldung(ctx.http_text(url))
        except netutil.FetchError:
            art = None
        if not art:  # höchstens fünf Versuche, danach wird die Meldung aufgegeben
            offen[url] += 1
            if offen[url] >= 5:
                del offen[url]
            continue
        del offen[url]
        orte = [o for o in ctx.source_orte(source) if ort in art["ort"].lower()] or ctx.match(art["titel"] + "\n" + art["text"], source)
        if orte:
            items.append({"uid": url, "titel": art["titel"], "text": art["text"], "url": url,
                          "datum": art["datum"] or ctx.now.strftime("%Y-%m-%d"), "orte": orte})
    stats["relevant"], stats["offen"] = len(items), len(offen)
    ctx.seen[merker] = {"relevant": True, "t": ctx.now_iso(), "kw": ctx.kw_for(source),
                        "letzte": max([letzte] + [e["id"] for e in gefunden]), "offen": offen}
    return items, stats


# --------------------------------------------------------------------------- Freiwillige Feuerwehr: Einsatzliste
_STICHWORTE = [
    (r"vu.*klemm", "Verkehrsunfall, Person eingeklemmt"), (r"vu.*ohne", "Verkehrsunfall ohne Verletzte"), (r"\bvu\b", "Verkehrsunfall mit Verletzten"),
    (r"t(?:ü|ue)rnot", "Türnotöffnung"), (r"\böl", "Ölspur"), (r"\bbma\b", "Brandmeldeanlage ausgelöst"), (r"\bgas\b", "Gasgeruch oder Gasaustritt"),
    (r"^b:?\s*geb", "Alarm Gebäudebrand"), (r"^b:?\s*klein", "Kleinbrand"), (r"^b:?\s*wald", "Waldbrand"), (r"gefahrgut", "Gefahrgut"),
    (r"^h:?\s*(?:klein|hilfeleistung)", "Hilfeleistung"),
]


def parse_feuerwehr(html_src, base_url):
    """Einsatzliste: 'TT.MM.JJJJ um HH:MM Uhr', Überschrift 'Nr.:145/2026 H:Türnotöffnung', kurzer Text."""
    out = []
    for e in link_eintraege(html_src, r"/einsaetze/ansicht/(\d+)"):
        zeiten = re.findall(r"(\d{1,2}\.\d{1,2}\.\d{4}) um (\d{1,2}:\d{2}) Uhr", e["vor"])
        if not zeiten or e["id"] in [x["id"] for x in out]:
            continue  # Laufband am Seitenanfang: ohne Uhrzeit
        m = re.match(r"^\D*(\d+)/\d{4}\s*-?\s*(.*)$", e["titel"])
        stichwort = (m.group(2) if m else e["titel"]).strip()
        text = re.split(r"\n(?:20\d\d\n|\d{1,2}\.\d{1,2}\.\d{4} um )", "\n" + e["text"] + "\n")[0]
        text = " ".join(z for z in text.split("\n") if z and not _GENERISCH_RE.match(z) and not re.match(r"^20\d\d$|^\d+ Einsätze$", z))
        name = next((n for p, n in _STICHWORTE if re.search(p, stichwort, re.IGNORECASE)), stichwort)
        out.append({"id": e["id"], "url": urljoin(base_url, e["href"]), "datum": dmy_to_iso(zeiten[-1][0]), "uhrzeit": zeiten[-1][1],
                    "nr": m.group(1) if m else "", "stichwort": stichwort, "titel": name, "text": text[:600]})
    return out


def fetch_feuerwehr(source, ctx):
    einsaetze = parse_feuerwehr(ctx.http_text(source["listing_url"]), source["listing_url"])
    if not einsaetze:
        raise netutil.FetchError("keine Einsätze auf der Seite erkannt")
    grenze = (ctx.now - timedelta(days=ctx.config.get("retention_days", 120))).strftime("%Y-%m-%d")
    items = []
    for e in einsaetze:
        # Personen im Gleis: aus Rücksicht auf Betroffene nicht übernehmen
        if (e["datum"] or "") < grenze or re.search(r"schiene|suizid", e["stichwort"], re.IGNORECASE):
            continue
        items.append({"uid": "einsatz-%s" % e["id"], "titel": "Feuerwehr %s: %s" % (source["ort_name"], e["titel"]), "url": e["url"],
                      "text": e["text"] or "Alarmierung um %s Uhr, Stichwort „%s“." % (e["uhrzeit"], e["stichwort"]), "datum": e["datum"]})
    return items, {"gefunden": len(einsaetze), "relevant": len(items)}


# --------------------------------------------------------------------------- Landkreis Oberhavel
def parse_oberhavel_meldung(html_src):
    """Nur der Artikel selbst: Die Navigation der Seite nennt alle Gemeinden und darf nicht mitgelesen werden."""
    zeilen = html_to_text(html_src).split("\n")
    start = next((i for i, z in enumerate(zeilen) if re.match(r"^\W*Datum:\s*\d{1,2}\.\d{1,2}\.\d{4}", z)), None)
    if start is None:
        start = next((i + 1 for i, z in enumerate(zeilen[:-1]) if re.match(r"^\W*Datum:$", z)), None)
    if start is None:
        return None
    ende = next((i for i in range(start + 1, len(zeilen)) if re.match(r"^\W*(?:nach oben|zurück\s*$)", zeilen[i], re.IGNORECASE)), None)
    if ende is None:
        return None
    return {"datum": dmy_to_iso(zeilen[start]), "text": "\n".join(z for z in zeilen[start + 1:ende] if "©" not in z)}


def fetch_oberhavel(source, ctx):
    eintraege = link_eintraege(ctx.http_text(source["listing_url"]), r"/Pressemitteilungen/[^?]+\.php\?[^\"]*FID=([\d.]+)")
    urls = {}
    for e in eintraege:
        urls.setdefault(e["id"], (urljoin(source["listing_url"], e["href"]), e["titel"], _letzte_datumszeile(e["vor"])))
    if not urls:
        raise netutil.FetchError("keine Pressemitteilungen auf der Übersichtsseite erkannt")
    stats = {"gefunden": len(urls), "geladen": 0, "relevant": 0, "nicht_lesbar": 0}
    items = []
    for fid, (url, titel, tag) in urls.items():
        key = "oberhavel:%s:%s" % (fid, tag or "")  # wiederkehrende Meldungen behalten ihre Nummer, wechseln aber das Datum
        if ctx.is_known(key, source):
            stats["relevant"] += 1 if ctx.seen[key].get("relevant") else 0
            continue
        if ctx.fetched_articles >= ctx.max_new:
            break
        ctx.fetched_articles += 1
        stats["geladen"] += 1
        try:
            art = parse_oberhavel_meldung(ctx.http_text(url))
        except netutil.FetchError:
            continue
        if not art:
            stats["nicht_lesbar"] += 1
        orte = ctx.match(titel + "\n" + art["text"], source) if art else []
        ctx.seen[key] = {"relevant": bool(orte), "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
        if orte:
            stats["relevant"] += 1
            items.append({"uid": key, "titel": titel, "text": art["text"][:3500], "url": url,
                          "datum": tag or art["datum"] or ctx.now.strftime("%Y-%m-%d"), "orte": orte})
    if stats["geladen"] and stats["nicht_lesbar"] == stats["geladen"] and stats["geladen"] >= 5:
        raise netutil.FetchError("Pressemitteilungen nicht lesbar, Seitenaufbau geändert?")
    return items, stats


# --------------------------------------------------------------------------- Museum Reinickendorf (Kulturkalender der Startseite)
_MUSEUM_TAG_RE = re.compile(r"(\d{2}\.\d{2}\.\d{4})(?:\s*[–-]\s*(\d{2}\.\d{2}\.\d{4}))?")
_MUSEUM_ZEIT_RE = re.compile(r"(\d{1,2}:\d{2})(?:\s*[–-]\s*(\d{1,2}:\d{2}))?\s*Uhr")


def parse_museum(html_src, base_url):
    """Karten 'Art / Haus / Datum, Uhrzeit / Titel'. im_haus=False: Termin findet woanders statt (GalerieETAGE, Spaziergänge)."""
    out = []
    for e in link_eintraege(html_src, r"/termine/([^/?#\"]+)/"):
        davor = " | ".join(e["vor"].split("\n")[-4:])
        treffer = list(_MUSEUM_TAG_RE.finditer(davor))
        if not treffer:
            continue
        m = treffer[-1]
        haus = re.search(r"(GalerieETAGE,\s*)?Museum Reinickendorf[\s|]*$", davor[:m.start()])
        art = davor[:haus.start()].strip(" |").split(" | ")[-1] if haus else ""
        zeit = _MUSEUM_ZEIT_RE.search(davor[m.end():])
        tag = dmy_to_iso(m.group(1))
        if not tag:
            continue
        titel = re.sub(r"\s*\+\+\+.*?\+\+\+\s*", " ", e["titel"]).strip() or e["titel"]
        out.append({"id": e["id"], "titel": titel, "url": urljoin(base_url, e["href"]), "tag": tag, "ende": dmy_to_iso(m.group(2) or "") or tag,
                    "zeit": "–".join(x for x in zeit.groups() if x) if zeit else None, "art": art, "im_haus": bool(haus and not haus.group(1))})
    return out


def fetch_museum(source, ctx):
    heute = ctx.now.strftime("%Y-%m-%d")
    events = parse_museum(ctx.http_text(source["listing_url"]), source["listing_url"])
    if not events:
        raise netutil.FetchError("keine Termine auf der Seite erkannt")
    items, serien, ausgeblendet = [], {}, 0
    for e in sorted(events, key=lambda x: (x["tag"], x["zeit"] or "")):
        if e["ende"] < heute:
            continue
        serien[e["titel"]] = serien.get(e["titel"], 0) + 1
        if not e["im_haus"] or serien[e["titel"]] > source.get("max_per_serie", 3):
            ausgeblendet += 1
            continue
        laeuft = e["ende"] > e["tag"] and e["tag"] <= heute
        bis = "bis %s" % ".".join(reversed(e["ende"].split("-"))) if e["ende"] > e["tag"] else ""
        items.append({"uid": "termin:%s:%s" % (e["id"], e["tag"]), "titel": e["titel"], "url": e["url"], "datum": ctx.now_iso(), "am_ort": True,
                      "text": " · ".join(x for x in (e["art"], e["zeit"] and e["zeit"] + " Uhr", bis, source.get("ort_name")) if x),
                      "termine": [e["ende"] if laeuft else e["tag"]], "termin_zeit": e["zeit"]})
    return items, {"gefunden": len(events), "relevant": len(items), "ausgeblendet": ausgeblendet}


# --------------------------------------------------------------------------- Vereinskalender (WordPress, The Events Calendar)
def parse_tribe_events(data):
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise netutil.FetchError("Vereinskalender: unerwartetes Datenformat")
    out = []
    for e in data["events"]:
        titel = re.sub(r"\s+", " ", html_to_text(e.get("title") or "")).strip()
        start, ende = str(e.get("start_date") or ""), str(e.get("end_date") or "")
        if not titel or not re.match(r"\d{4}-\d{2}-\d{2}", start):
            continue
        ort = e.get("venue") if isinstance(e.get("venue"), dict) else {}
        von, bis = start[11:16], ende[11:16]
        zeit = None if e.get("all_day") or not von else von + ("–" + bis if bis and bis != von and ende[:10] == start[:10] else "")
        out.append({"id": e.get("id"), "titel": titel, "url": e.get("url") or "", "tag": start[:10], "ende": max(start[:10], ende[:10]), "zeit": zeit,
                    "ort": " ".join(html_to_text(str(ort.get(k) or "")) for k in ("venue", "address", "zip", "city")).strip(),
                    "info": html_to_text(e.get("description") or "")})
    return out


def fetch_tribe_events(source, ctx):
    heute, items, ausgeblendet = ctx.now.strftime("%Y-%m-%d"), [], 0
    events = parse_tribe_events(ctx.http_json(source["api_url"]))
    for e in events:
        if e["ende"] < heute:
            continue
        if e["ort"] and not re.search(source["ort_muster"], e["ort"], re.IGNORECASE):  # Ausflug, z. B. in eine Arena
            ausgeblendet += 1
            continue
        items.append({"uid": "termin:%s:%s" % (e["id"], e["tag"]), "titel": e["titel"], "url": e["url"], "datum": ctx.now_iso(), "am_ort": not e["ort"],
                      "text": " · ".join(x for x in (e["ort"] or source.get("ort_name"), e["zeit"] and e["zeit"] + " Uhr", e["info"]) if x),
                      "termine": [max(heute, e["tag"])], "termin_zeit": e["zeit"]})
    return items, {"gefunden": len(events), "relevant": len(items), "ausgeblendet": ausgeblendet}


# --------------------------------------------------------------------------- Bezirksverordnetenversammlung (Pressemitteilungen)
_MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"]
_BVV_RE = re.compile(r"(\d{1,2})\.\s*(%s)\s+(\d{4})\s*(?:<[^>]*>|[–—-]|\s)*?<a\b[^>]*?href=\"([^\"]*bezirksverordnetenversammlung/artikel\.\d+\.php)\"[^>]*>(.*?)</a>"
                     % "|".join(_MONATE), re.IGNORECASE | re.DOTALL)


def parse_bvv_liste(html_src):
    """Zeilen '2. Dezember 2026 – Titel'. Manche Links auf der Seite haben keinen führenden Schrägstrich."""
    out = []
    for m in _BVV_RE.finditer(_unescape(html_src or "").replace("\xa0", " ")):
        titel = re.sub(r"\s+", " ", html_to_text(m.group(5))).strip()
        monat = [x.lower() for x in _MONATE].index(m.group(2).lower()) + 1
        tag = dmy_to_iso("%s.%d.%s" % (m.group(1), monat, m.group(3)))
        if titel and tag:
            out.append({"titel": titel, "tag": tag, "url": "https://www.berlin.de/ba-reinickendorf/" + m.group(4).split("ba-reinickendorf/")[-1]})
    return out


def parse_bvv_artikel(html_src):
    """Text zwischen Überschrift und Kontaktblock (dort steht die Adresse des BVV-Büros)."""
    zeilen = html_to_text(re.split(r"</h1\s*>", html_src or "", maxsplit=1, flags=re.IGNORECASE)[-1]).split("\n")
    out = []
    for z in zeilen:
        if z.strip() == "Kontakt" or FOOTER_RE.match(z):
            break
        if z.strip() and not z.startswith("Direkt zur "):
            out.append(z)
    return "\n".join(out)[:3500]


def fetch_bvv(source, ctx):
    liste = parse_bvv_liste(ctx.http_text(source["listing_url"]))
    if not liste:
        raise netutil.FetchError("keine Pressemitteilungen auf der Seite erkannt")
    stats, items = {"gefunden": len(liste), "geladen": 0, "relevant": 0}, []
    for e in liste[: source.get("max_links", 40)]:
        if ctx.is_known(e["url"], source):
            stats["relevant"] += 1 if ctx.seen[e["url"]].get("relevant") else 0
            continue
        if ctx.fetched_articles >= ctx.max_new:
            break
        ctx.fetched_articles += 1
        stats["geladen"] += 1
        try:
            text = parse_bvv_artikel(ctx.http_text(e["url"]))
        except netutil.FetchError:
            continue  # nächster Lauf versucht es erneut
        orte = ctx.match(e["titel"] + "\n" + text, source)
        ctx.seen[e["url"]] = {"relevant": bool(orte), "t": ctx.now_iso(), "kw": ctx.kw_for(source)}
        if orte:
            stats["relevant"] += 1
            items.append({"uid": e["url"], "titel": e["titel"], "text": text, "url": e["url"], "datum": e["tag"], "orte": orte})
    return items, stats


FETCHERS = {
    "museum": fetch_museum,
    "tribe_events": fetch_tribe_events,
    "bvv_presse": fetch_bvv,
    "vbb_haltestellen": fetch_haltestellen,
    "baustellen_bb": fetch_baustellen_bb,
    "autobahn": fetch_autobahn,
    "gemeinde_baustellen": fetch_gemeinde_baustellen,
    "nolis": fetch_nolis,
    "nolis_termine": fetch_nolis_termine,
    "polizei_bb": fetch_polizei_bb,
    "feuerwehr_liste": fetch_feuerwehr,
    "oberhavel_presse": fetch_oberhavel,
    "osm_orte": fetch_osm_orte,
    "nina": fetch_nina,
    "berlin_de_listing": fetch_berlin_de,
    "strassenbau_liste": fetch_strassenbau,
    "wordpress": fetch_wordpress,
    "viz_baustellen": fetch_viz,
    "kalender": fetch_kalender,
    "veranstaltungsseite": fetch_veranstaltungsseite,
    "newsliste": fetch_newsliste,
    "ekbo_wochen": fetch_ekbo_wochen,
    "churchdesk_events": fetch_churchdesk_events,
    "churchdesk_blog": fetch_churchdesk_blog,
    "jahresprogramm": fetch_jahresprogramm,
    "schulkalender": fetch_schulkalender,
    "vbb_stoerungen": fetch_vbb_stoerungen,
}
