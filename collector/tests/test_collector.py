"""Tests mit synthetischen Beispieldaten (keine echten Meldungen, kein Netzwerk)."""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import collect  # noqa: E402
import sources  # noqa: E402
import textutil  # noqa: E402
from geo import Geocoder  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
CONFIG = collect.load_json(os.path.join(os.path.dirname(HERE), "config.json"), {})
NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


class TextUtilTests(unittest.TestCase):
    def test_html_to_text_skips_scripts_and_keeps_lines(self):
        text = textutil.html_to_text(fixture("polizei_article_frohnau.html"))
        self.assertNotIn("ignorieren", text)
        self.assertIn("Polizeimeldung vom 15.12.2026\nReinickendorf\nNr. 0289", text)

    def test_mentions_frohnau(self):
        self.assertTrue(textutil.mentions_frohnau("Es geschah in Frohnau."))
        self.assertTrue(textutil.mentions_frohnau("PLZ 13465 Berlin"))
        self.assertFalse(textutil.mentions_frohnau("Tegel und Hermsdorf"))

    def test_find_streets(self):
        found = textutil.find_streets("Am Ludolfingerplatz und in der Zeltinger Straße 12 sowie Hubertusstr. 5.")
        names = [n for n, _ in found]
        self.assertIn("Ludolfingerplatz", names)
        self.assertIn("Zeltinger Straße", names)
        self.assertIn(("Zeltinger Straße", "12"), found)
        self.assertIn("Hubertusstraße", names)

    def test_find_streets_ignores_sentence_start(self):
        self.assertEqual(textutil.find_streets("Der Weg war weit. Die Straße war leer."), [])

    def test_classify(self):
        self.assertEqual(textutil.classify("Neubau und Bebauungsplan für Wohnungen"), "wohnen")
        self.assertEqual(textutil.classify("S-Bahn Sperrung", force="polizei"), "polizei")
        self.assertEqual(textutil.classify("Nichts Besonderes"), "oeffentlich")

    def test_classify_title_beats_location_mentions(self):
        text = "Gastgeber und das Publikum waren begeistert. Treffpunkt am S-Bahnhof Frohnau, mit dem Bus anreisen."
        self.assertEqual(textutil.classify(text, title="Lesung im Centre Bagatelle"), "oeffentlich")
        self.assertEqual(textutil.classify("S-Bahnhof Frohnau"), "oeffentlich")
        self.assertEqual(textutil.classify("Sperrung der S-Bahn", title="S-Bahn fällt aus"), "verkehr")


class ParserTests(unittest.TestCase):
    def test_berlin_article(self):
        art = sources.parse_berlin_article(fixture("polizei_article_frohnau.html"))
        self.assertEqual(art["title"], "Testmeldung: Fahrraddiebstahl am Bahnhof")
        self.assertEqual(art["date"], "2026-12-15")
        self.assertEqual(art["district"], "Reinickendorf")
        self.assertIn("S-Bahnhof Frohnau", art["body"])
        self.assertNotIn("Impressum", art["body"])

    def test_berlin_article_with_joint_notice(self):
        art = sources.parse_berlin_article(fixture("polizei_article_other.html"))
        self.assertEqual(art["district"], "Reinickendorf")
        self.assertTrue(art["body"].startswith("In Tegel"))

    def test_feed(self):
        entries = sources.parse_feed(fixture("dorfzeitung_feed.xml"))
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["datum"], "2026-12-26T09:30:00Z")
        self.assertIn("Bebauungsplan", entries[0]["text"])

    def test_viz_filters_to_frohnau(self):
        data = json.loads(fixture("viz.json"))
        items, total = sources.parse_viz(data, CONFIG["frohnau"]["bbox"], "2026-12-27T00:00:00Z")
        self.assertEqual(total, 2)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["uid"], "T1")
        self.assertAlmostEqual(items[0]["lat"], 52.633)
        self.assertEqual(items[0]["gueltig_bis"], "2027-02-27T23:00:00Z")


class NinaTests(unittest.TestCase):
    def test_parse_nina(self):
        data = [
            {"id": "dwd.2.49.0.0.276.0.DWD.PVW.1", "sent": "2026-12-27T10:00:00+01:00",
             "i18nTitle": {"de": "Amtliche WARNUNG vor FROST"},
             "payload": {"id": "x", "data": {"provider": "DWD", "severity": "Minor", "msgType": "Alert",
                                             "area": {"type": "ZGEM", "data": "Berlin"}}}},
            {"id": "a2", "payload": {"data": {"headline": "Aufgehoben", "msgType": "Cancel"}}},
            {"nonsense": True},
        ]
        items = sources.parse_nina(data, "2026-12-27T12:00:00Z")
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["titel"].startswith("⚠ Amtliche WARNUNG"))
        self.assertIn("DWD", items[0]["text"])
        self.assertTrue(items[0]["datum"].startswith("2026-12-27"))

    def test_parse_nina_ungueltig(self):
        self.assertEqual(sources.parse_nina({"fehler": 1}, "2026-12-27T12:00:00Z"), [])


class UnscharfTests(unittest.TestCase):
    def test_schreibvarianten(self):
        kws = ["Frohnau", "Zeltinger", "Schönfließer"]
        self.assertTrue(textutil.mentions_frohnau("Berlin-FROHNAU wird schöner", kws))
        self.assertTrue(textutil.mentions_frohnau("Froh\u00adnauer Kantorei", kws))
        self.assertTrue(textutil.mentions_frohnau("Schoenfliesser Strasse gesperrt", kws))
        self.assertFalse(textutil.mentions_frohnau("Tegel und Hermsdorf", kws))


class SprunglinkTitelTests(unittest.TestCase):
    def test_sprunglink_ist_kein_titel(self):
        page = ("<html><body><h1>Fuchssteinerweg wird erneuert</h1><p>Direkt zur Kontaktinformation</p>"
                "<p>Pressemitteilung vom 23.10.2026</p><p>Der Bau beginnt im November.</p></body></html>")
        art = sources.parse_berlin_article(page)
        self.assertEqual(art["title"], "Fuchssteinerweg wird erneuert")


class SourceFilterTests(unittest.TestCase):
    def _ctx(self, pages, seen=None, keywords=None):
        cfg = json.loads(json.dumps(CONFIG))
        if keywords is not None:
            cfg["frohnau"]["keywords"] = keywords
            cfg["frohnau"]["street_keywords"] = []
        return sources.Context(cfg, seen if seen is not None else {}, http_text=lambda url: pages[url], now=NOW)

    def test_wordpress_require_keyword_filters_entries(self):
        src = {"feed_url": "f", "listing_url": "l", "require_keyword": True}
        feed = fixture("dorfzeitung_feed.xml")
        items, stats = sources.fetch_wordpress(src, self._ctx({"f": feed}, keywords=["Ludolfingerplatz"]))
        self.assertEqual([i["uid"] for i in items], ["https://example.org/frohnau/neubau"])
        items, _ = sources.fetch_wordpress(src, self._ctx({"f": feed}, keywords=["Nirgendwo"]))
        self.assertEqual(items, [])

    def test_bekannte_artikel_zaehlen_in_der_anzeige(self):
        src = {"feed_url": "f", "listing_url": "l", "require_keyword": False, "feed_pages": 2}
        feed = fixture("dorfzeitung_feed.xml")
        pages = {"f": feed, "f?paged=2": "<rss><channel></channel></rss>"}
        items, stats = sources.fetch_wordpress(src, self._ctx(pages))
        self.assertEqual(stats["relevant"], len(items))
        seen = {}
        ctx = self._ctx(pages, seen=seen)
        sources.fetch_wordpress(src, ctx)
        items2, stats2 = sources.fetch_wordpress(src, self._ctx(pages, seen=ctx.seen))
        self.assertEqual(items2, [])  # nichts Neues ...
        self.assertEqual(stats2["relevant"], stats["relevant"])  # ... aber die Anzeige zählt die bekannten mit

    def test_changed_keywords_recheck_old_rejected_articles(self):
        url = "https://www.berlin.de/polizei/polizeimeldungen/2026/pressemitteilung.1.php"
        listing = '<a href="%s">x</a>' % url
        src = {"listing_url": "https://www.berlin.de/polizei/polizeimeldungen/", "link_pattern": 'href="([^"]*pressemitteilung\\.\\d+\\.php)"'}
        pages = {src["listing_url"]: listing, url: fixture("polizei_article_frohnau.html")}
        seen = {url: {"relevant": False, "t": "2026-12-01T00:00:00Z", "kw": "alt"}}
        items, _ = sources.fetch_berlin_de(src, self._ctx(pages, seen))
        self.assertEqual(len(items), 1)  # wegen neuem Schlüsselwort-Stand erneut geprüft
        again, _ = sources.fetch_berlin_de(src, self._ctx(pages, seen))
        self.assertEqual(again, [])  # jetzt als geprüft gemerkt


class StreetKeywordTests(unittest.TestCase):
    def test_context_uses_street_keywords(self):
        ctx = sources.Context(CONFIG, {}, http_text=lambda u: "", now=NOW)
        self.assertTrue(textutil.mentions_frohnau("Sperrung Wilsbergzeile ab Montag", ctx.keywords))
        self.assertTrue(textutil.mentions_frohnau("Bauarbeiten in der Remstaler Str.", ctx.keywords))
        self.assertFalse(textutil.mentions_frohnau("Sperrung Kurfürstendamm und Hauptstraße", ctx.keywords))


class TermineTests(unittest.TestCase):
    def test_termine_im_text(self):
        f = textutil.find_event_dates
        self.assertEqual(f("Vortrag am 2. Dezember um 19 Uhr", "2026-11-29"), ["2026-12-02"])
        self.assertEqual(f("Markt am 5. und 6. Dezember", "2026-11-29"), ["2026-12-05", "2026-12-06"])
        self.assertEqual(f("Samstag, 17. Januar 2027, 19:30 Uhr", "2026-12-28"), ["2027-01-17"])
        self.assertEqual(f("Sitzung am 14.01. um 19.30 Uhr", "2026-12-28"), ["2027-01-14"])

    def test_keine_falschen_termine(self):
        f = textutil.find_event_dates
        self.assertEqual(f("Pressemitteilung vom 29.11.2026. Sperrung bis 31.12.", "2026-11-29"), [])
        self.assertEqual(f("Am 8. Mai 1945 endete der Krieg", "2026-11-29"), [])
        self.assertEqual(f("Beginn um 10.30 Uhr, Preis 3.50 Euro", "2026-12-28"), [])
        self.assertEqual(f("Der 31. Februar", "2026-12-28"), [])

    def test_bis_zaehlt_nur_mit_beginn(self):
        self.assertEqual(textutil.find_event_dates("Ausstellung vom 5.1. bis 31.3.", "2026-12-28"), ["2027-01-05", "2027-03-31"])

    def test_wants_termine(self):
        self.assertTrue(collect.wants_termine({"kind": "wordpress"}, "oeffentlich"))
        self.assertFalse(collect.wants_termine({"kind": "wordpress"}, "polizei"))
        self.assertFalse(collect.wants_termine({"kind": "nina"}, "oeffentlich"))
        self.assertFalse(collect.wants_termine({"kind": "wordpress", "termine": False}, "oeffentlich"))


class KalenderTests(unittest.TestCase):
    def _ctx(self, pages):
        return sources.Context(json.loads(json.dumps(CONFIG)), {}, http_text=lambda url: pages[url], now=NOW)

    def test_parse_kalender(self):
        ev = sources.parse_kalender(fixture("kalender_liste.html"), "https://www.berlin.de/land/kalender/index.php?c=9")
        self.assertEqual(len(ev), 5)
        self.assertEqual(ev[0]["titel"], "Vorlesestunde in der Stadtteilbibliothek Frohnau")
        self.assertEqual((ev[0]["tag"], ev[0]["von"], ev[0]["bis"]), ("2027-01-08", "15:00", "16:00"))
        self.assertEqual(ev[0]["ort"], "Stadtteilbibliothek Frohnau in Reinickendorf")
        self.assertTrue(ev[0]["url"].startswith("https://www.berlin.de/land/kalender/index.php?detail=1001"))
        self.assertEqual(ev[3]["bis"], None)

    def test_fetch_kalender_filtert_und_begrenzt_serien(self):
        src = {"listing_url": "http://x/?d={heute}&ls={ls}", "page_size": 10, "max_pages": 3, "max_per_serie": 3}
        leer = "<html><body></body></html>"
        pages = {"http://x/?d=27.12.2026&ls=0": fixture("kalender_liste.html"),
                 "http://x/?d=27.12.2026&ls=10": leer, "http://x/?d=27.12.2026&ls=20": leer}
        items, stats = sources.fetch_kalender(src, self._ctx(pages))
        self.assertEqual(stats["gefunden"], 5)
        self.assertEqual(stats["je_seite"], [5, 0, 0])
        self.assertEqual(stats["zeitraum"], "2027-01-08 bis 2027-01-29")
        self.assertEqual([i["termine"] for i in items], [["2027-01-08"], ["2027-01-15"], ["2027-01-22"]])  # Tegel raus, 4. Termin raus
        self.assertEqual(items[0]["termin_zeit"], "15:00–16:00 Uhr")
        self.assertEqual(items[2]["termin_zeit"], "15:00 Uhr")

    def test_fetch_kalender_fehler_erste_seite(self):
        def boom(url):
            raise sources.netutil.FetchError("HTTP 404")
        ctx = sources.Context(json.loads(json.dumps(CONFIG)), {}, http_text=boom, now=NOW)
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_kalender({"listing_url": "http://x/{heute}/{ls}"}, ctx)


class NewslisteTests(unittest.TestCase):
    HTML = """<html><body><div class="news">
    <a href="index.php?article_id=121&amp;news=1120#news-top"><span>1. Herren</span><h3>Wichtige Hinweise zum Spiel!</h3><span>01.07.2026</span></a>
    <a href="index.php?article_id=121&amp;news=1119#news-top"><h3>Zurück an die alte Wirkungsstätte!</h3><span>Verein</span><span>30.06.2026</span></a>
    <span>14.05.2026</span><a href="index.php?article_id=121&amp;news=1108#news-top"><span>Trainerteam 2026/2027</span></a>
    <a href="index.php?article_id=121&amp;news=1090#news-top"><h3>Neue Öffnungszeiten</h3><span>Verein</span></a>
    <a href="index.php?article_id=79">Saller Vereinsshop 05.05.2026</a>
    <a href="index.php?article_id=121&amp;news=1999#news-top"><h3>Zukunft</h3><span>01.01.2030</span></a>
    </div></body></html>"""
    SRC = {"listing_urls": ["https://frohnauersc.de/index.php?article_id=121"],
           "link_pattern": r"frohnauersc\.de/index\.php\?article_id=121&news=\d+",
           "ort_name": "Frohnauer SC, Schönfließer Straße 13", "max_items": 15}

    def test_nur_datierte_meldungen(self):
        ctx = sources.Context(json.loads(json.dumps(CONFIG)), {}, http_text=lambda u: self.HTML, now=NOW)
        items, stats = sources.fetch_newsliste(self.SRC, ctx)
        self.assertEqual([i["titel"] for i in items],
                         ["Wichtige Hinweise zum Spiel!", "Zurück an die alte Wirkungsstätte!", "Trainerteam 2026/2027"])
        self.assertEqual(items[0]["datum"][:10], "2026-07-01")
        self.assertEqual(items[2]["datum"][:10], "2026-05-14")  # Datum steht vor dem Link
        self.assertTrue(items[0]["text"].startswith("Frohnauer SC, Schönfließer Straße 13"))
        self.assertEqual(items[0]["url"], "https://frohnauersc.de/index.php?article_id=121&news=1120")
        self.assertEqual(stats["relevant"], 3)  # ohne Datum, Zukunft und fremder Link ausgelassen

    def test_fehler_wird_weitergegeben(self):
        def boom(u):
            raise sources.netutil.FetchError("HTTP 500")
        ctx = sources.Context(json.loads(json.dumps(CONFIG)), {}, http_text=boom, now=NOW)
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_newsliste(self.SRC, ctx)


class EkboTests(unittest.TestCase):
    SRC = {"week_url": "https://ekbo-termine.de/veranstaltungen-in-der-woche?week={week}",
           "detail_url": "https://www.ekbo-termine.de/veranstaltung_im_detail{id}.html", "weeks_from": 0, "weeks_to": 1,
           "ort_name": "Johanneskirche Frohnau, Zeltinger Platz 18", "max_items": 30, "max_detail_per_run": 25}
    WEEK0 = """<h1>Veranstaltungen in der Woche vom 28.12.2026 bis 03.01.2027</h1>
      <div>Do, 31.12. 17 Uhr <a href="/veranstaltung_im_detail700001.html?popup=3">Silvestergottesdienst</a> Ev. Kirchengemeinde Frohnau</div>
      <div>Fr, 1.1. 11 Uhr <a href="/veranstaltung_im_detail700002.html?popup=3">Neujahrsgottesdienst</a> Ev. Kirchengemeinde Klitten, Boxberg</div>"""
    WEEK1 = """<h1>Veranstaltungen in der Woche vom 04.01.2027 bis 10.01.2027</h1>
      <div>So, 10.1. 10 Uhr <a href="/veranstaltung_im_detail700003.html?popup=3">Gottesdienst - auch im Livestream</a> Kirchengemeinde Frohnau</div>"""
    PAGES = {
        "https://ekbo-termine.de/veranstaltungen-in-der-woche?week=0": WEEK0,
        "https://ekbo-termine.de/veranstaltungen-in-der-woche?week=1": WEEK1,
        "https://www.ekbo-termine.de/veranstaltung_im_detail700001.html":
            "<html><head><title>Do, 31.12.2026 17 Uhr : Silvestergottesdienst</title></head><body>Johanneskirche Frohnau Zeltinger Platz 18 13465 Berlin</body></html>",
        "https://www.ekbo-termine.de/veranstaltung_im_detail700002.html":
            "<html><head><title>Fr, 1.1.2027 11 Uhr : Neujahrsgottesdienst</title></head><body>Boxberg Klitten</body></html>",
        "https://www.ekbo-termine.de/veranstaltung_im_detail700003.html":
            "<html><head><title>So, 10.1.2027 10 Uhr : Gottesdienst - auch im Livestream</title></head><body>Zeltinger Platz 18, Frohnau</body></html>",
    }

    def _ctx(self, seen=None):
        self.fetched = []

        def http_text(url):
            self.fetched.append(url)
            if url in self.PAGES:
                return self.PAGES[url]
            raise sources.netutil.FetchError("HTTP 404 (%s)" % url)
        return sources.Context(json.loads(json.dumps(CONFIG)), seen if seen is not None else {}, http_text=http_text, now=NOW)

    def test_detail_titel(self):
        d = sources.parse_ekbo_detail("<title>So, 15.2.2026 10 Uhr : Gottesdienst - auch im Livestream</title>", None)
        self.assertEqual(d, {"tag": "2026-02-15", "zeit": "10:00 Uhr", "titel": "Gottesdienst - auch im Livestream"})
        d = sources.parse_ekbo_detail("<title>Sa, 25.1.2025 9 Uhr : Studientage: Der Kirchbau</title>", None)
        self.assertEqual(d["titel"], "Studientage: Der Kirchbau")
        self.assertIsNone(sources.parse_ekbo_detail("<title>Veranstaltungen</title>", None))

    def test_nur_frohnau_termine(self):
        ctx = self._ctx()
        items, stats = sources.fetch_ekbo_wochen(self.SRC, ctx)
        self.assertEqual([i["titel"] for i in items], ["Silvestergottesdienst", "Gottesdienst - auch im Livestream"])
        self.assertEqual(items[0]["termine"], ["2026-12-31"])
        self.assertEqual(items[0]["termin_zeit"], "17:00 Uhr")
        self.assertTrue(items[0]["text"].startswith("Johanneskirche Frohnau, Zeltinger Platz 18"))
        self.assertNotIn("Neujahrsgottesdienst", " ".join(i["titel"] for i in items))  # fremde Gemeinde: geprüft, aber verworfen
        self.assertEqual(stats["wochen_gelesen"], 2)
        self.assertEqual(stats["wochen"], "28.12.2026 … 10.01.2027")

    def test_einzelseiten_werden_gemerkt(self):
        seen = {}
        sources.fetch_ekbo_wochen(self.SRC, self._ctx(seen))
        ctx = self._ctx(seen)
        items, _ = sources.fetch_ekbo_wochen(self.SRC, ctx)
        self.assertEqual(len(items), 2)
        self.assertEqual([u for u in self.fetched if "detail" in u], [])  # nichts erneut geladen, auch das Verworfene nicht

    def test_fehler_wenn_keine_woche_lesbar(self):
        def boom(u):
            raise sources.netutil.FetchError("HTTP 500")
        ctx = sources.Context(json.loads(json.dumps(CONFIG)), {}, http_text=boom, now=NOW)
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_ekbo_wochen(self.SRC, ctx)


class StrassenAbkuerzungTests(unittest.TestCase):
    def test_str_mit_punkt(self):
        self.assertEqual(textutil.find_streets("Senheimer Str. 35-37, 13465 Berlin"), [("Senheimer Straße", "35")])
        self.assertEqual(textutil.find_streets("Zeltinger Platz 18"), [("Zeltinger Platz", "18")])


class ChurchdeskTests(unittest.TestCase):
    SRC = {"widget_url": "https://widget.churchdesk.com/de/w/587/event/2zfo1I_iEH4K/{page}/1355051", "max_pages": 6, "max_items": 40,
           "url": "https://www.ekg-frohnau.de/veranstaltungen"}

    def _ctx(self, html):
        self.fetched = []

        def http_text(url):
            self.fetched.append(url)
            return html
        return sources.Context(json.loads(json.dumps(CONFIG)), {}, http_text=http_text, now=NOW)

    def test_termine_aus_widget(self):
        items, stats = sources.fetch_churchdesk_events(self.SRC, self._ctx(fixture("churchdesk_widget.html")))
        self.assertEqual([i["titel"] for i in items],
                         ["Ökumenischer Gottesdienst zum Jahreswechsel", "Regionaler Gottesdienst  in der Dorfkirche Alt-Hermsdorf", "Taizé-Gebet"])
        self.assertEqual(items[0]["termine"], ["2026-12-31"])
        self.assertEqual(items[0]["termin_zeit"], "18:00 Uhr")      # 17:00 UTC = 18:00 Berlin (Winterzeit)
        self.assertEqual(items[2]["termin_zeit"], "19:30 Uhr")
        # Text ohne doppelte Uhrzeit und ohne Adresse (beides steht schon in Etikett und Ort)
        self.assertEqual(items[0]["text"], "Johanneskirche Frohnau · Pfarrerin Dr. Elisabeth Roth, Gemeindereferentin Katrin Schmidt, Orgel: Olav Zimmermann")
        self.assertNotIn("Uhr", items[0]["text"])
        self.assertNotIn("13465", items[0]["text"])
        # Koordinaten kommen aus der Terminverwaltung
        self.assertEqual((items[0]["lat"], items[0]["lng"], items[0]["ort"]), (52.6341846, 13.2919723, "Zeltinger Platz 18"))
        self.assertEqual((items[2]["lat"], items[2]["lng"]), (52.63578, 13.296309))
        # Hermsdorf liegt außerhalb von Frohnau: kein Pin, aber der Ortsname steht im Text
        self.assertNotIn("lat", items[1])
        self.assertIn("Dorfkirche Alt-Hermsdorf", items[1]["text"])
        self.assertEqual(items[0]["url"], "https://www.ekg-frohnau.de/b/okumenischer-gottesdienst-zum-jahreswechsel-67231409")
        self.assertEqual(stats["gefunden"], 5)
        self.assertEqual(stats["relevant"], 3)   # abgesagt und vergangen fehlen
        self.assertEqual(stats["abgesagt"], 1)
        self.assertEqual(len(self.fetched), 1)   # totalPages == 1

    def test_blog_nachrichten(self):
        src = {"widget_url": "https://widget.churchdesk.com/de/w/587/blog/EZ4ATtRLsbgt/{page}/1355051", "max_pages": 2, "url": "https://www.ekg-frohnau.de/"}
        items, stats = sources.fetch_churchdesk_blog(src, self._ctx(fixture("churchdesk_blog.html")))
        self.assertEqual([i["titel"] for i in items], ["Öffnungszeiten des Gemeindebüros in den Weihnachtsferien", "Neuerungen im Jugendhaus Fuchssteinerweg"])
        self.assertEqual(items[0]["datum"], "2026-12-21T09:00:00+00:00")
        self.assertFalse(items[1]["text"].endswith("..."))
        self.assertEqual(items[0]["url"], "https://www.ekg-frohnau.de/b/offnungszeiten-248148")
        self.assertEqual(stats["gefunden"], 3)
        self.assertEqual(stats["relevant"], 2)  # Eintrag ohne Titel fehlt

    def test_sommerzeit(self):
        self.assertEqual(sources._berlin_local("2027-07-01T17:00:00.000Z"), ("2027-07-01", "19:00"))
        self.assertEqual(sources._berlin_local("2027-01-08T23:30:00.000Z"), ("2027-01-09", "00:30"))

    def test_seite_ohne_daten_ist_fehler(self):
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_churchdesk_events(self.SRC, self._ctx("<html>Access denied</html>"))


class JahresprogrammTests(unittest.TestCase):
    SRC = {"id": "buddhistisches_haus", "listing_urls": ["https://x.test/2026", "https://x.test/2027"],
           "banner_url": "https://x.test/", "ort_name": "Das Buddhistische Haus, Edelhofdamm 54", "max_items": 40}
    PAGES = {"https://x.test/2026": "dbh_jahresprogramm_2026.html", "https://x.test/2027": "dbh_jahresprogramm.html",
             "https://x.test/": "dbh_home.html"}

    def _ctx(self, pages=None):
        pages = pages or self.PAGES

        def http_text(url):
            if url in pages:
                return fixture(pages[url])
            raise sources.netutil.FetchError("HTTP 404 (%s)" % url)
        return sources.Context(json.loads(json.dumps(CONFIG)), {}, http_text=http_text, now=datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc))

    def test_zeilen_und_datumsformen(self):
        from datetime import date
        ev = sources.parse_jahresprogramm(fixture("dbh_jahresprogramm.html"), date(2026, 12, 28))
        by = {e["titel"]: e for e in ev}
        self.assertEqual(len(ev), 10)
        sem = by["5-tägiges Schweigeseminar mit Dr. Julia Harfensteller (deutsch)"]
        self.assertEqual((sem["start"].isoformat(), sem["ende"].isoformat()), ("2027-05-12", "2027-05-17"))
        kurs = by["10-tägiger Vipassanakurs mit Dr. Julia Harfensteller (englisch)"]
        self.assertEqual((kurs["start"].isoformat(), kurs["ende"].isoformat()), ("2027-07-29", "2027-08-08"))
        self.assertEqual((by["Katina-Fest"]["start"].isoformat(), by["Katina-Fest"]["ende"].isoformat()), ("2027-10-16", "2027-10-17"))
        jahr = by["6-tägiger Vipassanakurs mit Dr. Julia Harfensteller (deutsch)"]
        self.assertEqual((jahr["start"].isoformat(), jahr["ende"].isoformat()), ("2027-12-28", "2028-01-03"))
        self.assertEqual(by["Tag der Achtsamkeit, eintägiger Achtsamkeitskurs (deutsch)"]["start"].isoformat(), "2027-05-08")

    def test_vergangenes_faellt_weg_laufendes_bleibt(self):
        from datetime import date
        ev = sources.parse_jahresprogramm(fixture("dbh_jahresprogramm_2026.html"), date(2026, 12, 28))
        self.assertEqual([e["start"].isoformat() for e in ev], ["2026-12-26", "2026-12-31"])  # Kurs läuft noch bis 3.1.

    def test_fetch_items(self):
        items, stats = sources.fetch_jahresprogramm(self.SRC, self._ctx())
        self.assertEqual(stats["gefunden"], 12)
        self.assertEqual(len(items), 12)  # Hinweis-Kasten (24.-26.12.) ist abgelaufen und fehlt
        first = items[0]
        self.assertEqual(first["termine"], ["2026-12-26", "2027-01-03"])
        self.assertIn("Edelhofdamm 54", first["text"])
        self.assertIn("mehrtägig bis 03.01.2027", first["text"])
        self.assertEqual(len({i["uid"] for i in items}), 12)

    def test_hinweis_kasten_aktuell(self):
        pages = dict(self.PAGES)
        items, _ = sources.fetch_jahresprogramm(dict(self.SRC), self._ctx(pages))
        self.assertFalse([i for i in items if i["uid"].startswith("hinweis:")])
        # ohne Datum im Hinweis bleibt er stehen
        import tempfile
        ctx = self._ctx()
        orig = ctx.http_text
        ctx.http_text = lambda url: "<div class=\"messageck_title\">Haus wegen Umbau teilweise geschlossen</div>" if url == "https://x.test/" else orig(url)
        items, _ = sources.fetch_jahresprogramm(dict(self.SRC), ctx)
        self.assertEqual([i["titel"] for i in items if i["uid"].startswith("hinweis:")], ["Haus wegen Umbau teilweise geschlossen"])

    def test_eine_seite_faellt_aus(self):
        pages = dict(self.PAGES)
        del pages["https://x.test/2026"]
        items, _ = sources.fetch_jahresprogramm(self.SRC, self._ctx(pages))
        self.assertEqual(len(items), 10)

    def test_ort_wird_zur_strasse(self):
        items, _ = sources.fetch_jahresprogramm(self.SRC, self._ctx())
        queries = []

        class FakeGeo:
            def lookup(self, query):
                queries.append(query)
                return {"lat": 52.6391, "lng": 13.2866}
        item = collect.build_item({"id": "buddhistisches_haus", "name": "x", "kind": "jahresprogramm", "force_category": "oeffentlich",
                                   "url": "u"}, items[0], FakeGeo(), CONFIG, "2026-12-28T12:00:00Z")
        self.assertTrue(any("Edelhofdamm 54" in q for q in queries))
        self.assertEqual(item["kategorie"], "oeffentlich")
        self.assertEqual(item["termine"], ["2026-12-26", "2027-01-03"])


class SchulkalenderTests(unittest.TestCase):
    SRC = {"id": "ev_schule_termine", "json_url": "https://x.test/termine", "url": "https://x.test/seite",
           "ort_name": "Evangelische Schule Frohnau, Sigismundkorso 13", "max_items": 30,
           "include": ["tag der offenen tür", "fest\\b", "konzert", "theater"],
           "exclude": ["ferien", "fontanehaus", "elternabend"]}

    def _ctx(self, data):
        return sources.Context(json.loads(json.dumps(CONFIG)), {}, http_json=lambda url: data,
                               now=datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc))

    def test_nur_oeffentliches_am_eigenen_ort(self):
        items, stats = sources.fetch_schulkalender(self.SRC, self._ctx(json.loads(fixture("schulkalender.json"))))
        self.assertEqual(stats["gefunden"], 8)
        self.assertEqual([i["titel"] for i in items],
                         ["Schulfest und Tag der offenen Tür in der Grunschule", "Sommerfest der Oberstufe"])
        fest = items[0]
        self.assertEqual(fest["termine"], ["2027-06-18"])
        self.assertEqual(fest["termin_zeit"], "16:00 Uhr")
        sommer = items[1]
        self.assertEqual(sommer["termine"], ["2027-07-01", "2027-07-02"])  # Ende 3.7. 00:00 ist exklusiv
        self.assertIsNone(sommer["termin_zeit"])
        self.assertIn("vorläufig", sommer["text"])
        self.assertIn("mehrtägig bis 02.07.2027", sommer["text"])

    def test_falsches_format_ist_ein_fehler(self):
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_schulkalender(self.SRC, self._ctx({"fehler": True}))

    def test_ort_default_verortet_ohne_strasse(self):
        queries = []

        class FakeGeo:
            def lookup(self, query):
                queries.append(query)
                return {"lat": 52.6402, "lng": 13.2951}
        src = {"id": "ev_schule_news", "name": "x", "kind": "wordpress", "force_category": "oeffentlich", "termine": False,
               "ort_default": "Sigismundkorso 13, Frohnau"}
        raw = {"uid": "u1", "titel": "Der erste Schnee ist gefallen!", "text": "Die Kinder freuen sich.", "url": "https://x.test/a",
               "datum": "2026-12-11T10:00:00+00:00"}
        item = collect.build_item(src, raw, FakeGeo(), CONFIG, "2026-12-28T12:00:00Z")
        self.assertEqual(item["genauigkeit"], "adresse")
        self.assertEqual(item["ort"], "Sigismundkorso 13")
        self.assertTrue(any("Sigismundkorso 13" in q for q in queries))
        # Nennt der Text eine eigene Straße, hat die Vorrang
        raw2 = dict(raw, uid="u2", text="Konzert am Zeltinger Platz 18.")
        queries.clear()
        item2 = collect.build_item(src, raw2, FakeGeo(), CONFIG, "2026-12-28T12:00:00Z")
        self.assertTrue(item2["ort"].startswith("Zeltinger"))


class WordpressSucheTests(unittest.TestCase):
    SRC = {"id": "entwicklungsstadt_suche", "kind": "wordpress", "listing_urls": ["https://x.test/?s=Frohnau", "https://x.test/page/2/?s=Frohnau"],
           "require_keyword": True, "min_mentions": 3, "max_links": 30}
    A = "https://www.entwicklungsstadt.de/"

    def _ctx(self):
        pages = {
            "https://x.test/?s=Frohnau": fixture("entwicklungsstadt_suche.html"),
            self.A + "fuchssteinerweg-in-frohnau-naechste-baustelle-dauert-bis-ende-2027/": fixture("entwicklungsstadt_a1.html"),
            self.A + "fluechtlingsunterkunft-auf-stralau-anwohner-fordern-gemischtes-wohnen/": fixture("entwicklungsstadt_a2.html"),
            self.A + "komplette-liste-das-kostet-die-miete-in-berlins-ortsteilen/": fixture("entwicklungsstadt_a3.html"),
            self.A + "letzter-bauabschnitt-reinickendorf-erneuert-zeltinger-strasse/": fixture("entwicklungsstadt_a4.html"),
        }

        def http_text(url):
            if url in pages:
                return pages[url]
            raise sources.netutil.FetchError("HTTP 404 (%s)" % url)
        return sources.Context(json.loads(json.dumps(CONFIG)), {}, http_text=http_text, now=NOW)

    def test_suche_ohne_feed(self):
        ctx = self._ctx()
        items, stats = sources.fetch_wordpress(self.SRC, ctx)
        self.assertEqual(stats["quelle"], "html")
        self.assertEqual(stats["gefunden"], 4)  # Seite 2 fehlt (404), Seite 1 reicht
        titles = [i["titel"] for i in items]
        self.assertEqual(titles, ["Fuchssteinerweg in Frohnau: Nächste Baustelle dauert bis Ende 2027",
                                  "Letzter Bauabschnitt: Reinickendorf erneuert Zeltinger Straße"])  # Frohnau nur im Titel/Straße oder oft im Text
        self.assertEqual(items[0]["datum"], "2026-10-23T09:47:42Z")
        self.assertIn("bis Ende 2027 saniert", items[0]["text"])
        self.assertNotIn("Impressum", items[0]["text"])  # nur der Inhaltsbereich
        # beim nächsten Lauf werden bekannte Artikel nicht erneut geladen
        again, stats2 = sources.fetch_wordpress(self.SRC, ctx)
        self.assertEqual(again, [])
        self.assertEqual(stats2["relevant"], 2)

    def test_alle_listenseiten_fehlen(self):
        ctx = sources.Context(json.loads(json.dumps(CONFIG)), {}, http_text=lambda url: (_ for _ in ()).throw(sources.netutil.FetchError("HTTP 500")), now=NOW)
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_wordpress(self.SRC, ctx)


class VbbStoerungenTests(unittest.TestCase):
    SRC = {"id": "sbahn", "url": "https://x.test/", "ort_name": "S-Bahnhof Frohnau", "min_ausfaelle": 2, "min_verspaetungen": 3,
           "api_urls": ["https://a.test/dep", "https://b.test/dep"]}

    def _ctx(self, answers):
        def http_json(url):
            a = answers[url]
            if isinstance(a, Exception):
                raise a
            return json.loads(fixture(a))
        return sources.Context(json.loads(json.dumps(CONFIG)), {}, http_json=http_json, now=NOW)

    def test_warnung_ausfall_verspaetung(self):
        items, stats = sources.fetch_vbb_stoerungen(self.SRC, self._ctx({"https://a.test/dep": "vbb_abfahrten.json"}))
        by = {i["titel"]: i for i in items}
        self.assertEqual(stats["gefunden"], 7)
        warn = by["S1: Zugausfälle wegen Weichenstörung"]
        self.assertEqual(warn["gueltig_bis"][:10], "2026-12-29")
        self.assertIn("Linien S1", warn["text"])
        self.assertNotIn("fahrt_bis", warn)  # amtlicher Hinweis mit eigener Gültigkeit
        self.assertEqual(by["Verspätungen über 10 Minuten (S1, S85)"]["fahrt_bis"], "2026-12-29T04:50:00Z")
        self.assertIn("S-Bahnhof Frohnau", warn["text"])
        self.assertNotIn("<b>", warn["text"])
        self.assertIn("2 Abfahrten fallen aus (S1, S85)", by)
        self.assertIn("Verspätungen über 10 Minuten (S1, S85)", by)
        self.assertIn("S1: Ersatzverkehr mit Bussen – 06:10 Uhr Richtung Wannsee", by)  # Hinweis ohne Erklärung: Fahrt nennen
        self.assertIn("06:00 Uhr Richtung Wannsee, 06:10 Uhr", by["2 Abfahrten fallen aus (S1, S85)"]["text"])
        self.assertIn("3 Abfahrten betroffen: 05:30 Uhr Richtung Wannsee, 05:40 Uhr Richtung Oranienburg", by["Verspätungen über 10 Minuten (S1, S85)"]["text"])
        self.assertNotIn("Geringe Auslastung erwartet", by)    # einfache Hinweise zählen nicht
        self.assertEqual(len({i["uid"] for i in items}), len(items))

    def test_hinweise_ohne_erklaerung_nennen_die_fahrt(self):
        def ab(zeit, ziel, text, aus=False):
            return {"plannedWhen": "2026-12-30T%s:00+01:00" % zeit, "direction": ziel, "cancelled": aus, "line": {"name": "S1"},
                    "remarks": [{"type": "status", "text": text}] if text else []}
        src = dict(self.SRC, ort_name="S-Bahnhof Hermsdorf")
        eine = [ab("22:00", "S Wannsee Bhf (Berlin)", "S1: Fällt aus", True)]
        halt = [ab("22:%02d" % m, "S Oranienburg Bhf", "Halt entfällt") for m in (40, 5, 10, 15, 20, 25, 30)]
        items, _ = sources.parse_vbb_stoerungen({"departures": eine + halt}, src, "x")
        self.assertEqual([i["titel"] for i in items], ["S1: Fällt aus – 22:00 Uhr Richtung Wannsee", "S1: Halt entfällt (7 Fahrten)"])
        self.assertTrue(items[1]["text"].startswith("S-Bahnhof Hermsdorf · Linien S1 · Betroffen: 22:05 Uhr Richtung Oranienburg, 22:10 Uhr"))
        self.assertTrue(items[1]["text"].endswith("und 2 weitere"))
        self.assertEqual([i["fahrt_bis"] for i in items], ["2026-12-30T21:00:00Z", "2026-12-30T21:40:00Z"])  # danach blendet die App sie aus
        fertig = collect.build_item(dict(src, name="x", kind="vbb_stoerungen", orte=["hermsdorf"]), items[0], VereineKulturTests.Geo(), CONFIG, "x")
        self.assertEqual(fertig["fahrt_bis"], "2026-12-30T21:00:00Z")
        items, _ = sources.parse_vbb_stoerungen({"departures": eine + [ab("22:20", "S Frohnau (Berlin)", "S1: Fällt aus", True)]}, src, "x")
        self.assertEqual([i["titel"] for i in items], ["2 Abfahrten fallen aus (S1)"])  # nicht doppelt
        self.assertIn("22:00 Uhr Richtung Wannsee, 22:20 Uhr Richtung Frohnau", items[0]["text"])

    def test_ruhiger_betrieb_keine_meldungen(self):
        items, stats = sources.fetch_vbb_stoerungen(self.SRC, self._ctx({"https://a.test/dep": "vbb_ruhig.json"}))
        self.assertEqual(items, [])
        self.assertEqual(stats["gefunden"], 1)

    def test_ausweichdienst_und_totalausfall(self):
        err = sources.netutil.FetchError("HTTP 429")
        items, stats = sources.fetch_vbb_stoerungen(self.SRC, self._ctx({"https://a.test/dep": err, "https://b.test/dep": "vbb_ruhig.json"}))
        self.assertEqual(stats["dienst"], "b.test")
        with self.assertRaises(sources.netutil.FetchError) as cm:
            sources.fetch_vbb_stoerungen(self.SRC, self._ctx({"https://a.test/dep": err, "https://b.test/dep": err}))
        self.assertIn("a.test", str(cm.exception))

    def test_ort_wird_der_bahnhof(self):
        items, _ = sources.fetch_vbb_stoerungen(self.SRC, self._ctx({"https://a.test/dep": "vbb_abfahrten.json"}))
        queries = []

        class FakeGeo:
            def lookup(self, query):
                queries.append(query)
                return {"lat": 52.6334, "lng": 13.2897}
        item = collect.build_item(dict(self.SRC, name="x", kind="vbb_stoerungen", force_category="verkehr"), items[0], FakeGeo(), CONFIG, "2026-12-29T04:00:00Z")
        self.assertEqual(item["kategorie"], "verkehr")
        self.assertEqual(item["ort"], "S-Bahnhof Frohnau")
        self.assertNotIn("termine", item)


class VeranstaltungsseiteTests(unittest.TestCase):
    SRC = {"listing_urls": ["https://www.centre-bagatelle.de/veranstaltungen"], "ort_name": "Centre Bagatelle",
           "link_pattern": r"centre-bagatelle\.de/[a-z0-9_-]+/[^/?#]+/?$", "exclude_prefixes": ["veranstaltungen"], "site_words": ["Centre Bagatelle", "Kulturhaus"]}

    PAGES = {
        "https://www.centre-bagatelle.de/veranstaltungen": None,  # wird aus der Fixture gefüllt
        "https://www.centre-bagatelle.de/events/neujahrskonzert/":
            '<html><head><meta property="og:title" content="Neujahrskonzert mit der Band Shmaltz &#8211; Centre Bagatelle"></head></html>',
        "https://www.centre-bagatelle.de/musik/its-dan-tastic-ii/":
            "<html><head><title>Dan Popek: It's Dan-tastic | Kulturhaus Centre Bagatelle</title></head><body><h1>Dan Popek: It's Dan-tastic</h1></body></html>",
    }

    def _ctx(self, seen=None):
        pages = dict(self.PAGES)
        pages["https://www.centre-bagatelle.de/veranstaltungen"] = fixture("veranstaltungsseite.html")
        self.fetched = []

        def http_text(url):
            self.fetched.append(url)
            if url in pages:
                return pages[url]
            raise sources.netutil.FetchError("HTTP 404 (%s)" % url)
        return sources.Context(json.loads(json.dumps(CONFIG)), seen if seen is not None else {}, http_text=http_text, now=NOW)

    def test_karten_werden_gelesen(self):
        items, stats = sources.fetch_veranstaltungsseite(self.SRC, self._ctx())
        self.assertEqual([i["termine"][0] for i in items], ["2027-01-01", "2027-01-08", "2027-01-16"])
        self.assertEqual(items[0]["titel"], "Neujahrskonzert mit der Band Shmaltz")  # von der Einzelseite, ohne Anhängsel
        self.assertEqual(items[0]["termin_zeit"], "17:00 Uhr")
        self.assertNotIn("Freitag", items[0]["text"])  # Datumsfragmente stehen nicht im Text
        self.assertNotIn("01.", items[0]["text"].split(" · "))
        self.assertTrue(items[0]["text"].startswith("Centre Bagatelle · 17:00 Uhr"))
        self.assertEqual(items[1]["titel"], "Dan Popek: It's Dan-tastic")  # Datum steht vor dem Link
        self.assertEqual(items[1]["url"], "https://www.centre-bagatelle.de/musik/its-dan-tastic-ii/")
        self.assertEqual(items[2]["titel"], "Abend mit Gedichten und Musik")  # ohne Überschrift: längstes Textstück
        titles = " ".join(i["titel"] for i in items)
        self.assertNotIn("vorbei", titles)       # vergangener Termin
        self.assertNotIn("Malkurs", titles)      # kein Datum
        self.assertEqual(stats["relevant"], 3)

    def test_titel_wird_gemerkt_und_nicht_erneut_geladen(self):
        seen = {}
        sources.fetch_veranstaltungsseite(self.SRC, self._ctx(seen))
        self.assertIn("https://www.centre-bagatelle.de/events/neujahrskonzert/", seen)
        ctx = self._ctx(seen)
        items, stats = sources.fetch_veranstaltungsseite(self.SRC, ctx)
        self.assertNotIn("https://www.centre-bagatelle.de/events/neujahrskonzert/", self.fetched)
        self.assertEqual(items[0]["titel"], "Neujahrskonzert mit der Band Shmaltz")

    def test_landmarke_verortet(self):
        self.assertIn("Centre Bagatelle", textutil.find_landmarks("Centre Bagatelle · 17:00 Uhr"))


class TermineEinbauTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.geo = Geocoder(os.path.join(self.tmp, "g.json"), "test", CONFIG["frohnau"]["bbox"], delay=0, fetch_json=lambda u: [])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_item_bekommt_termine(self):
        src = {"id": "dorfzeitung", "name": "Dorfzeitung", "kind": "wordpress", "fallback_category": "oeffentlich"}
        raw = {"uid": "u1", "titel": "Neujahrskonzert", "text": "Das Konzert findet am 10. Januar um 17 Uhr statt.",
               "url": "https://example.org/1", "datum": "2026-12-20"}
        item = collect.build_item(src, raw, self.geo, CONFIG, "2026-12-27T12:00:00Z")
        self.assertEqual(item["termine"], ["2027-01-10"])

    def test_polizei_ohne_termine(self):
        src = {"id": "polizei", "name": "Polizei", "kind": "berlin_de_listing", "force_category": "polizei"}
        raw = {"uid": "u2", "titel": "Einbruch", "text": "Der Täter flüchtete am 30. Dezember.", "url": "https://example.org/2",
               "datum": "2026-12-20"}
        item = collect.build_item(src, raw, self.geo, CONFIG, "2026-12-27T12:00:00Z")
        self.assertNotIn("termine", item)


class HermsdorfTests(unittest.TestCase):
    BEIDE = {"orte": ["frohnau", "hermsdorf"]}

    def _ctx(self, pages=None, seen=None):
        return sources.Context(json.loads(json.dumps(CONFIG)), seen if seen is not None else {},
                               http_text=lambda u: pages[u], http_json=lambda u: pages[u], now=NOW)

    def test_zuordnung_im_text(self):
        ctx = self._ctx()
        for text, soll in [
            ("Unfall in Hermsdorf", ["hermsdorf"]), ("Einbruch in Frohnau", ["frohnau"]),
            ("Neue Wege in Frohnau und Hermsdorf", ["frohnau", "hermsdorf"]),
            ("Bauarbeiten im Falkentaler Steig", ["hermsdorf"]), ("Sperrung Veltheimstr. 5", ["hermsdorf"]),
            ("13467 Berlin", ["hermsdorf"]), ("Sanierung Hermsdorfer Damm", ["hermsdorf"]),
            ("Sperrung der Frohnauer Straße", ["frohnau", "hermsdorf"]),
            ("Brand in der Hermsdorfer Straße in Wittenau", []), ("Stau am Hermsdorfer Kreuz", []),
            ("A111, Anschlussstelle Hermsdorfer Damm", []), ("Tegel, Berliner Straße", []),
        ]:
            self.assertEqual(ctx.match(text, self.BEIDE), soll, text)
        self.assertEqual(ctx.match("Unfall in Hermsdorf", {}), [])  # Quelle nur für Frohnau

    def test_gewuenschte_quellen(self):
        beide = {s["id"] for s in CONFIG["sources"] if "hermsdorf" in (s.get("orte") or [])}
        self.assertEqual(beide, {"polizei", "bezirksamt", "bezirksamt_jahr", "strassenbau", "ordnungsamt", "forsten", "raz", "viz", "viz_tic", "nina", "dorfzeitung_hermsdorf", "osm_orte", "haltestellen", "baustellen_bb",
                                 "museum_reinickendorf", "vfb_hermsdorf", "vfb_hermsdorf_termine", "bvv", "sbahn_hermsdorf", "autobahn"})

    def test_viz_nach_ortsgrenze(self):
        def f(i, lat, lng):
            return {"type": "Feature", "properties": {"id": i, "street": i}, "geometry": {"type": "Point", "coordinates": [lng, lat]}}
        data = {"features": [f("zeltinger", 52.6336, 13.2911), f("s-hermsdorf", 52.6182, 13.3068), f("grenze", 52.62651, 13.29069),
                             f("b96", 52.6440, 13.3140), f("tegel", 52.5900, 13.2850)]}
        src = dict(self.BEIDE, data_urls=["u"])
        items, stats = sources.fetch_viz(src, self._ctx({"u": data}))
        self.assertEqual({i["uid"]: i["orte"] for i in items},
                         {"zeltinger": ["frohnau"], "s-hermsdorf": ["hermsdorf"], "grenze": ["frohnau", "hermsdorf"], "b96": ["frohnau"]})
        self.assertEqual(stats["relevant"], 4)

    def test_alte_treffer_werden_einmal_neu_gelesen(self):
        url = "https://x.test/1.php"
        seite = "<h1>Radweg</h1><p>Pressemitteilung vom 01.12.2026</p><p>Der neue Radweg verbindet künftig die Ortsteile Frohnau und Hermsdorf.</p>"
        src = dict(self.BEIDE, listing_url="l", link_pattern='href="([^"]+)"')
        seen = {url: {"relevant": True, "kw": "alt", "t": "x"}}
        pages = {"l": '<a href="%s">x</a>' % url, url: seite}
        items, _ = sources.fetch_berlin_de(src, self._ctx(pages, seen))
        self.assertEqual(items[0]["orte"], ["frohnau", "hermsdorf"])
        self.assertEqual(sources.fetch_berlin_de(src, self._ctx(pages, seen))[0], [])
        seen[url]["kw"] = "alt"  # reine Frohnau-Quelle: bekannte Treffer bleiben unangetastet
        self.assertEqual(sources.fetch_berlin_de(dict(src, orte=None), self._ctx(pages, seen))[0], [])

    def test_verortung_in_hermsdorf(self):
        with tempfile.TemporaryDirectory() as tmp:
            urls = []

            def fetch(url):
                urls.append(url)
                return [{"lat": "52.6150", "lon": "13.3100"}]
            geo = Geocoder(os.path.join(tmp, "g.json"), "t", CONFIG["frohnau"]["bbox"], delay=0, fetch_json=fetch)
            src = {"id": "p", "name": "P", "kind": "berlin_de_listing", "force_category": "polizei"}
            raw = {"uid": "1", "titel": "Unfall", "text": "In der Heinsestraße 5.", "url": "u", "datum": "2026-12-20", "orte": ["hermsdorf"]}
            item = collect.build_item(src, raw, geo, CONFIG, "2026-12-27T12:00:00Z")
            self.assertEqual((item["ort"], item["lat"], item["orte"]), ("Heinsestraße 5", 52.615, ["hermsdorf"]))
            self.assertIn("Hermsdorf", urls[0])
            item = collect.build_item(src, dict(raw, text="Am S-Bahnhof Hermsdorf."), geo, CONFIG, "2026-12-27T12:00:00Z")
            self.assertEqual((item["ort"], item["lat"]), ("S-Bahnhof Hermsdorf", 52.618169))
            item = collect.build_item(src, dict(raw, text="Ohne Straße."), geo, CONFIG, "2026-12-27T12:00:00Z")
            self.assertEqual((item["ort"], item["lat"]), ("Hermsdorf", None))


class BaustellenTests(unittest.TestCase):
    BEIDE = {"orte": ["frohnau", "hermsdorf"]}

    def _ctx(self, pages, seen=None, max_new=None):
        cfg = json.loads(json.dumps(CONFIG))
        if max_new:
            cfg["max_new_articles_per_run"] = max_new
        self.geladen = []

        def http_text(url):
            self.geladen.append(url)
            if url not in pages:
                raise sources.netutil.FetchError("HTTP 404")
            return pages[url]
        return sources.Context(cfg, seen if seen is not None else {}, http_text=http_text, now=NOW)

    def test_zeitpunkte(self):
        for text, beginn, soll in [
            ("4.Quartal 2025", False, "2025-12-31"), ("3.Quartal 2024", True, "2024-07-01"), ("Ende 4.Quartal 2027", False, "2027-12-31"),
            ("Ende 2026", False, "2026-12-31"), ("2031", False, "2031-12-31"), ("25. August 2026", False, "2026-08-25"),
            ("Anfang 2.Quartal 2026", True, "2026-04-01"), ("ab 1. bzw. 2.Quartal 2025", True, "2025-04-01"), ("Mai 2027", False, "2027-05-31"),
        ]:
            self.assertEqual(textutil.parse_zeitpunkt(text, beginn).isoformat(), soll, text)
        self.assertIsNone(textutil.parse_zeitpunkt("offen"))

    def test_bauende_im_artikel(self):
        f = textutil.find_bauende
        self.assertEqual(f("X: Nächste Baustelle dauert bis Ende 2027", "", "2026-10-23"), "2027-12-31")
        self.assertEqual(f("Weg", "Die Bauarbeiten sollen bis zum vierten Quartal 2027 dauern.", "2026-10-23"), "2027-12-31")
        self.assertEqual(f("Straße gesperrt", "Die Sperrung gilt bis voraussichtlich 15. März 2027.", "2026-12-01"), "2027-03-15")
        self.assertEqual(f("Straße wird erneuert", "Die Arbeiten beginnen ab dem 26. Oktober 2026, und dauern etwa acht Wochen.", "2026-10-19"), "2026-12-21")
        self.assertIsNone(f("Straße nach Bauarbeiten wieder frei", "Bauarbeiten bis Ende 2027.", "2026-10-18"))
        self.assertIsNone(f("Sanierung", "Rund 13 Monate haben die Sanierungsarbeiten gedauert.", "2026-10-18"))
        self.assertIsNone(f("Klima", "Berlin will bis 2045 klimaneutral werden.", "2026-10-18"))

    def test_strassenbau_uebersicht(self):
        src = dict(self.BEIDE, listing_url="https://b.test/x/strassenbau/artikel.9.php")
        items, stats = sources.fetch_strassenbau(src, self._ctx({src["listing_url"]: fixture("strassenbau_uebersicht.html")}))
        self.assertEqual((stats["gefunden"], stats["vor_ort"], stats["laut_plan_beendet"], stats["relevant"]), (3, 2, 1, 1))
        it = items[0]
        self.assertEqual((it["titel"], it["orte"], it["datum"], it["laeuft_bis"], it["url"]),
                         ("Instandsetzung der Teststraße", ["frohnau", "hermsdorf"], "2026-08-10", "2027-12-31", "https://b.test/x/strassenbau/artikel.3.php"))
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_strassenbau(src, self._ctx({src["listing_url"]: "<p>leer</p>"}))

    def test_jahresliste_wird_durchgeblaettert(self):
        def liste(eintraege):
            return "".join('<li>%s 10:00 Uhr <a href="/p/%d.php">x</a></li>' % e for e in eintraege)
        art = "<h1>Weg</h1><p>Pressemitteilung vom 01.12.2026</p><p>Es geht um einen Weg im schönen Ortsteil Hermsdorf in Berlin.</p>"
        basis = "https://b.test/2026/"
        pages = {basis: liste([("20.12.2026", 1), ("01.12.2026", 2)]), basis + "?s=2": liste([("20.11.2026", 3), ("19.10.2026", 4)]),
                 basis + "?s=3": liste([("01.06.2026", 5), ("01.02.2026", 6)]), basis + "?s=4": liste([("01.01.2026", 7)])}
        pages.update({"https://b.test/p/%d.php" % n: art for n in range(1, 8)})
        src = dict(self.BEIDE, id="j", listing_url="https://b.test/{year}/", link_pattern='href="(/p/\\d+\\.php)"', page_param="s", max_links=99)
        seen = {}
        items, stats = sources.fetch_berlin_de(src, self._ctx(pages, seen, max_new=3))
        self.assertEqual((len(items), stats["seiten"]), (3, 3))  # Seite 3 reicht über den Aufbewahrungszeitraum hinaus
        items, stats = sources.fetch_berlin_de(src, self._ctx(pages, seen, max_new=30))
        self.assertEqual((len(items), stats["seiten"]), (3, 3))  # Rest wird im nächsten Lauf nachgeholt
        items, stats = sources.fetch_berlin_de(src, self._ctx(pages, seen))
        self.assertEqual((len(items), stats["seiten"]), (0, 1))  # danach genügt die erste Seite

    def test_gleicher_artikel_erscheint_einmal(self):
        a = {"id": "dorfzeitung:1", "url": "u", "orte": ["frohnau"], "_artikel": True}
        b = {"id": "dorfzeitung_hermsdorf:1", "url": "u", "orte": ["hermsdorf"], "laeuft_bis": "2027-01-01", "_artikel": True}
        c, d = {"id": "viz:1", "url": "v", "orte": ["frohnau"]}, {"id": "viz:2", "url": "v", "orte": ["frohnau"]}
        out = collect.zusammenlegen([a, b, c, d])
        self.assertEqual(len(out), 3)
        self.assertEqual((out[0]["orte"], out[0]["laeuft_bis"]), (["frohnau", "hermsdorf"], "2027-01-01"))


class KeineStrasseTests(unittest.TestCase):
    def test_woerter_die_keine_strassen_sind(self):
        text = "Läufer und Käufer der Bäckerei Laufer trafen sich am Sportplatz und am Spielplatz 3 neben dem Gehweg."
        self.assertEqual(textutil.find_streets(text), [])
        namen = [n for n, _ in textutil.find_streets("Vom Zeltinger Platz über Fuchsring und Laurinsteig.")]
        self.assertEqual(sorted(namen), ["Fuchsring", "Laurinsteig", "Zeltinger Platz"])

    def test_gesperrter_steg_ist_verkehr(self):
        t = "Fürst-Bismarck-Steg über das Tegeler Fließ ab sofort gesperrt"
        self.assertEqual(textutil.classify(t, title=t), "verkehr")


class OsmOrteTests(unittest.TestCase):
    DATEN = {"elements": [
        {"type": "node", "id": 1, "lat": 52.6170, "lon": 13.3080, "tags": {
            "amenity": "pharmacy", "name": "Testapotheke", "addr:street": "Teststraße", "addr:housenumber": "5",
            "opening_hours": "Mo-Fr 08:30-18:30; Sa 08:30-14:00; PH off", "phone": "+49 30 123 45 67", "website": "https://a.test/"}},
        {"type": "way", "id": 2, "center": {"lat": 52.6160, "lon": 13.3100}, "tags": {
            "amenity": "charging_station", "operator": "ubitricity Gesellschaft mbH", "capacity": "1", "socket:type2": "1",
            "socket:type2:output": "3.7 kW", "opening_hours": "24/7"}},
        {"type": "node", "id": 3, "lat": 52.6165, "lon": 13.3105, "tags": {"amenity": "charging_station", "access": "private"}},
        {"type": "node", "id": 4, "lat": 52.6020, "lon": 13.3370, "tags": {"amenity": "pharmacy", "name": "Anderswo"}}]}

    def _run(self, antworten):
        def http_json(url):
            a = antworten[url.split("?")[0]]
            if isinstance(a, Exception):
                raise a
            return a
        ctx = sources.Context(json.loads(json.dumps(CONFIG)), {}, http_json=http_json, now=NOW)
        src = {"orte": ["hermsdorf"], "api_urls": ["https://a.test/i", "https://b.test/i"]}
        return sources.fetch_osm_orte(src, ctx), ctx.feste_orte

    def test_apotheke_und_ladesaeule(self):
        (items, stats), orte = self._run({"https://a.test/i": sources.netutil.FetchError("HTTP 504"), "https://b.test/i": self.DATEN})
        self.assertEqual((items, stats["relevant"], stats["dienst"]), ([], 2, "b.test"))
        a, l = orte["apotheken"][0], orte["laden"][0]
        self.assertEqual((a["adresse"], a["zeiten"], a["tel"], a["orte"]), ("Teststraße 5", "Mo–Fr 8:30–18:30, Sa 8:30–14:00", "030 1234567", ["hermsdorf"]))
        self.assertEqual((l["anbieter"], l["punkte"], l["leistung"], l["zeiten"]), ("ubitricity", 1, "3,7 kW (Typ 2)", "rund um die Uhr"))

    def test_abbruch_und_leere_antwort_sind_fehler(self):
        with self.assertRaises(sources.netutil.FetchError):
            self._run({"https://a.test/i": dict(self.DATEN, remark="runtime error: timeout"), "https://b.test/i": {"elements": []}})

    def test_datei_wird_geschrieben(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = json.loads(json.dumps(CONFIG))
            cfg["sources"] = [s for s in cfg["sources"] if s["id"] == "osm_orte"]
            fabrik = lambda c, seen: sources.Context(c, seen, http_json=lambda u: self.DATEN, now=NOW)
            r = collect.run(cfg, tmp, os.path.join(tmp, "s"), geocode=False, ctx_factory=fabrik, now=NOW)
            self.assertEqual(r["status"][0]["status"], "ok")
            self.assertEqual(len(collect.load_json(os.path.join(tmp, "orte_osm.json"), {})["laden"]), 1)


class GlienickeTests(unittest.TestCase):
    PB = "https://polizei.brandenburg.de/pressemeldungen"

    def _ctx(self, pages, seen=None, now=NOW):
        self.abgerufen = []

        def http_text(u):
            self.abgerufen.append(u)
            if u not in pages:
                raise sources.netutil.FetchError("HTTP 404 (%s)" % u)
            return pages[u]
        return sources.Context(json.loads(json.dumps(CONFIG)), seen if seen is not None else {}, http_text=http_text, http_json=http_text, now=now)

    def _src(self, sid):
        return json.loads(json.dumps(next(s for s in CONFIG["sources"] if s["id"] == sid)))

    # ---- Konfiguration und Zuordnung
    def test_quellen(self):
        ids = {s["id"] for s in CONFIG["sources"] if "glienicke" in (s.get("orte") or [])}
        self.assertEqual(ids, {"polizei", "bezirksamt", "raz", "viz", "viz_tic", "osm_orte", "glienicke_verkehr", "glienicke_aktuelles",
                               "glienicke_termine", "polizei_bb", "feuerwehr_glienicke", "oberhavel_presse", "dorfzeitung_glienicke", "nina_ohv", "haltestellen", "baustellen_bb",
                               "sv_glienicke", "bvv", "autobahn", "hohen_neuendorf", "muehlenbecker_land", "sbahn_bus_glienicke"})
        reihenfolge = [s["id"] for s in CONFIG["sources"]]  # doppelt eingestellte Meldungen gehören zur Verkehrsquelle
        self.assertLess(reihenfolge.index("glienicke_verkehr"), reihenfolge.index("glienicke_aktuelles"))
        self.assertTrue(all(s["kind"] in sources.FETCHERS for s in CONFIG["sources"] if s.get("enabled")))

    def test_andere_glienickes_zaehlen_nicht(self):
        ctx, alle = self._ctx({}), {"orte": ["frohnau", "hermsdorf", "glienicke"]}
        for text, soll in [
            ("Unfall in Glienicke/Nordbahn", ["glienicke"]), ("16548 Glienicke", ["glienicke"]), ("Die Gemeinde Glienicke lädt ein", ["glienicke"]),
            ("Buslinie zwischen Frohnau und Glienicke/Nordbahn", ["frohnau", "glienicke"]),
            ("Sperrung der Glienicker Brücke", []), ("Konzert im Schloss Glienicke", []), ("Brand in Groß Glienicke", []),
            ("Unfall Glienicker Straße in Köpenick", []), ("Baden im Glienicker See", []), ("Volkspark Klein-Glienicke", []),
        ]:
            self.assertEqual(ctx.match(text, alle), soll, text)

    def test_grenze(self):
        import geo
        orte = ["frohnau", "hermsdorf", "glienicke"]
        for lat, lng in [(52.635527, 13.313995), (52.63061, 13.31289), (52.639267, 13.317357), (52.63017, 13.330454), (52.633298, 13.344846),
                         (52.631653, 13.338698), (52.630008, 13.325798), (52.639006, 13.322688)]:  # alle Bushaltestellen im Ort
            self.assertEqual(geo._abstand_m(lat, lng, CONFIG["glienicke"]["grenze"]), 0.0)
        for lat, lng, soll in [(52.633, 13.290, ["frohnau"]), (52.618169, 13.306804, ["hermsdorf"]), (52.6315, 13.3400, ["glienicke"]), (52.59, 13.285, [])]:
            self.assertEqual(geo.orte_am_punkt(lat, lng, CONFIG, orte), soll)
        b = CONFIG["glienicke"]["bbox"]
        self.assertTrue(all(geo.in_bbox(p[0], p[1], b) for p in CONFIG["glienicke"]["grenze"]))

    def test_verortung_nur_im_ort(self):
        with tempfile.TemporaryDirectory() as tmp:
            urls, antwort = [], {"lat": "52.6335", "lon": "13.3290"}

            def fetch(u):
                urls.append(u)
                return [antwort]
            g = Geocoder(os.path.join(tmp, "g.json"), "t", CONFIG["frohnau"]["bbox"], delay=0, fetch_json=fetch)
            p = collect.locate("Einbruch in der Beethovenstraße.", g, ["glienicke"], CONFIG)
            self.assertEqual((p["ort"], p["lat"]), ("Beethovenstraße", 52.6335))
            self.assertIn("Glienicke%2FNordbahn", urls[0])
            self.assertNotIn("Berlin", urls[0])
            antwort.update(lat="52.6215", lon="13.3050")  # gleichnamige Straße in Hermsdorf
            self.assertIsNone(collect.locate("Einbruch in der Lindenstraße.", g, ["glienicke"], CONFIG))

    def test_strassen_mit_bindestrich_und_ohne_endung(self):
        self.assertEqual(textutil.find_streets("In der Franz-Schubert-Straße 5 und Salvador-Allende-Str. am Max-Beckmann-Platz"),
                         [("Franz-Schubert-Straße", "5"), ("Salvador-Allende-Straße", None), ("Max-Beckmann-Platz", None)])
        self.assertEqual(textutil.find_streets("Der E-Auto-Platz und die B96-Straße"), [])
        with tempfile.TemporaryDirectory() as tmp:
            g = Geocoder(os.path.join(tmp, "g.json"), "t", CONFIG["frohnau"]["bbox"], delay=0, fetch_json=lambda u: [{"lat": "52.6335", "lon": "13.3290"}])
            self.assertEqual(collect.locate("Havarie Am Sandkrug", g, ["glienicke"], CONFIG)["ort"], "Am Sandkrug")
            self.assertIsNone(collect.locate("Havarie Am Sandkrug", g, ["hermsdorf"], CONFIG))

    # ---- Gemeinde
    @staticmethod
    def _nolis(*eintraege):
        teile = []
        for nr, datum, rubrik, titel in eintraege:
            u = "https://www.glienicke.eu/portal/meldungen/meldung-%s-22451.html?rubrik=904000018" % nr
            teile.append('<div><p>%s</p><p>%s</p><h4><a href="%s">%s</a></h4><p><a href="javascript:void(0);"><img alt="Bild"><span>Bildtitel</span></a></p>'
                         '<p>© Gemeinde</p><p>Anreißer %s. <a href="%s"><span>weiterlesen</span></a></p></div>' % (datum, rubrik, u, titel, nr, u))
        return ('<nav><a href="/mein-glienicke/aktuelles/">Aktuelles</a></nav><main><p>Seite 1 von 3</p>%s<p>Seite 1 von 3</p>'
                '<a href="/portal/meldungen/uebersicht-0-22451.html?p0=2">2</a></main>' % "".join(teile))

    def test_nolis_liste(self):
        liste = sources.parse_nolis_liste(self._nolis((904013246, "10.11.2026", "Aktuelles", "Kanalreinigung &amp; Inspektion"), (904013245, "09.11.2026", "Verkehrsmeldungen", "Piratenspielplatz")), "https://www.glienicke.eu/")
        self.assertEqual([(e["id"], e["datum"], e["titel"], e["text"]) for e in liste], [
            ("904013246", "2026-11-10", "Kanalreinigung & Inspektion", "Anreißer 904013246."), ("904013245", "2026-11-09", "Piratenspielplatz", "Anreißer 904013245.")])
        self.assertEqual(liste[0]["url"], "https://www.glienicke.eu/portal/meldungen/meldung-904013246-22451.html")

    def test_nolis_volltext_anreisser_und_nachholen(self):
        src = self._src("glienicke_verkehr")
        u1, u2 = ("https://www.glienicke.eu/portal/meldungen/meldung-%d-22451.html" % n for n in (904013246, 904013116))
        seite1 = self._nolis((904013246, "10.12.2026", "Aktuelles", "Vollsperrung der Moskauer Straße"), (904013116, "09.12.2026", "Verkehrsmeldungen", "Gehweg gesperrt"))
        detail = ("<h1>Gemeinde Glienicke/Nordbahn</h1><h2>Vollsperrung der Moskauer Straße</h2><p>Die Straße wird vom 3. bis 20. Januar 2027 wegen Tiefbauarbeiten gesperrt.</p>"
                  "<p>Meldung vom 10.12.2026</p><p>Letzte Aktualisierung: 11.12.2026</p><p>Kontakt</p>")
        pages, seen = {src["listing_url"]: seite1, u1: detail}, {}
        items, stats = sources.fetch_nolis(src, self._ctx(pages, seen))
        self.assertEqual([i["text"] for i in items], ["Die Straße wird vom 3. bis 20. Januar 2027 wegen Tiefbauarbeiten gesperrt.", "Anreißer 904013116."])
        self.assertEqual((stats["offen"], stats["relevant"]), (1, 2))
        for _ in range(2):  # die nicht lesbare Seite wird insgesamt dreimal versucht
            self.assertEqual([i["url"] for i in sources.fetch_nolis(src, self._ctx(pages, seen))[0]], [u2])
        self.assertEqual(sources.fetch_nolis(src, self._ctx(pages, seen))[0], [])
        # dieselbe Meldung in der Rubrik "Aktuelles" erscheint nicht noch einmal
        akt = self._src("glienicke_aktuelles")
        self.assertEqual(sources.fetch_nolis(akt, self._ctx({akt["listing_url"]: seite1}, seen))[0], [])
        item = collect.build_item(src, items[0], Geocoder("/x", "t", CONFIG["frohnau"]["bbox"], enabled=False), CONFIG, "2026-12-27T12:00:00Z")
        self.assertEqual((item["kategorie"], item["laeuft_bis"], item["orte"]), ("verkehr", "2027-01-20", ["glienicke"]))

    def test_nolis_liest_alle_seiten_bis_alles_geladen_ist(self):
        src = dict(self._src("glienicke_aktuelles"), max_pages=5)
        l = src["listing_url"]
        pages = {l: self._nolis((904000101, "20.12.2026", "Aktuelles", "Eins")), l + "&p0=2": self._nolis((904000102, "10.12.2026", "Aktuelles", "Zwei")),
                 l + "&p0=3": self._nolis((904000103, "01.02.2025", "Aktuelles", "Uralt"))}
        d = "<h2>%s</h2><p>Text %s</p><p>Meldung vom 20.12.2026</p>"
        pages.update({"https://www.glienicke.eu/portal/meldungen/meldung-904000101-22451.html": d % ("Eins", 1), "https://www.glienicke.eu/portal/meldungen/meldung-904000102-22451.html": d % ("Zwei", 2)})
        seen = {}
        ctx = self._ctx(pages, seen)
        ctx.max_new = 1
        self.assertEqual([i["text"] for i in sources.fetch_nolis(src, ctx)[0]], ["Text 1", "Anreißer 904000102."])
        self.assertEqual([i["text"] for i in sources.fetch_nolis(src, self._ctx(pages, seen))[0]], ["Text 2"])
        self.assertEqual(sources.fetch_nolis(src, self._ctx(pages, seen))[0], [])
        self.assertEqual(self.abgerufen, [l])  # danach genügt die erste Seite

    def test_nolis_umbau_ist_ein_fehler(self):
        src = self._src("glienicke_aktuelles")
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_nolis(src, self._ctx({src["listing_url"]: "<h1>Wartung</h1>"}))

    def test_termine(self):
        def karte(nr, titel, datum, rest=""):
            u = "https://www.glienicke.eu/regional/veranstaltungen/x-%d-22451.html?naviID=1" % nr
            return ('<h5><a href="%s"><img alt="Detailinformationen"></a><a href="/veranstaltungen/veranstaltung/x-%d-22451.ical"><img alt="iCalendar"></a><button><img alt="aufklappen"></button>'
                    '<div><button>%s</button></div><div>%s</div></h5><div>%s</div>' % (u, nr, titel, datum, rest))
        html = (karte(904005987, "Ausstellung Alhambra", "bis Mi., 03.03.2027") + karte(904005965, "Silvester-Teamlauf", "Do., 31.12.2026, 10:30 - 13:00 Uhr", "<p>Sportplatz</p>")
                + karte(904006012, "Sitzung des Seniorenbeirates", "Mo., 11.01.2027, 16:00 Uhr", "<p>Märkische Allee 72</p><p>16548 Glienicke/Nordbahn</p>") + karte(904000001, "Vorbei", "Mo., 01.12.2026, 16:00 Uhr"))
        src = dict(self._src("glienicke_termine"), listing_urls=["u"], ausschliessen=None)
        items, stats = sources.fetch_nolis_termine(src, self._ctx({"u": html}))
        self.assertEqual([(i["titel"], i["termine"], i["termin_zeit"]) for i in items], [
            ("Ausstellung Alhambra", ["2027-03-03"], None), ("Silvester-Teamlauf", ["2026-12-31"], "10:30–13:00"), ("Sitzung des Seniorenbeirates", ["2027-01-11"], "16:00")])
        self.assertIn("läuft bis 03.03.2027", items[0]["text"])
        self.assertIn("Märkische Allee 72", items[2]["text"])

    def test_sitzungen_werden_ausgelassen(self):
        titel = ["Sitzung des Klimabeirates", "17. Sitzung des Ausschusses", "eventuelle Fortsetzung der 26. Sitzung der Gemeindevertretung",
                 "Fasching im Seniorenclub", "Große Prunksitzung", "Schul- und Hortcampus\x93"]
        html = "".join('<a href="/regional/veranstaltungen/x-90400%04d-22451.html"><img></a><button>%s</button><div>Do., 14.01.2027, 19:00 Uhr</div>' % (i, t) for i, t in enumerate(titel))
        items, stats = sources.fetch_nolis_termine(dict(self._src("glienicke_termine"), listing_urls=["u"]), self._ctx({"u": html}))
        self.assertEqual([i["titel"] for i in items], ["Fasching im Seniorenclub", "Große Prunksitzung", "Schul- und Hortcampus“"])
        self.assertEqual(stats["ausgeblendet"], 3)

    # ---- Polizei Brandenburg
    @staticmethod
    def _polizei(*eintraege):
        return "<main><h2>1 bis 10 von 164457 Meldungen</h2><ul>%s</ul></main>" % "".join(
            '<li><a href="/pressemeldung/{s}/{n}" title="Der Link öffnet die gesamte Meldung"><span>Der Link öffnet die gesamte Meldung</span></a>'
            '<h4>{d}, <a href="/pressemeldung/{s}/{n}">{t}</a></h4><p><span>(<strong><span>{o}</span></strong> - {k})<span><a href="/pressemeldung/{s}/{n}"></a></span></span></p></li>'
            .format(s="m-", n=n, d="29.12.2026", t=t, o=o, k=k) for n, t, o, k in eintraege)

    @staticmethod
    def _meldung(titel, ort, text):
        return ("<header><h1>Polizei</h1></header><article><h1>%s</h1><h2></h2><div><p>%s</p><p>( Oberhavel )</p></div><dl><dt>Kategorie</dt><dd><a href='/x'>Brände</a></dd><dt>Datum:</dt><dd>11.12.2026</dd></dl>"
                "<p><span>%s</span></p><div><h4>Verantwortlich:</h4><p>Karl-Gustav-Str. 1</p></div></article><h4>Das könnte Sie auch interessieren</h4>" % (titel, ort, text))

    def test_polizei_liste_und_meldung(self):
        l = sources.parse_polizei_bb_liste(self._polizei((5718129, "Schmiererei", "Bernau bei Berlin", "Barnim"), (5718120, "PKW vs. Fahrrad", "Frankfurt (Oder)", "Frankfurt (Oder)"),
                                                         (5718110, "Brand", "Glienicke/Nordbahn", "Oberhavel")), self.PB)
        self.assertEqual([(e["id"], e["titel"], e["datum"], e["ort"], e["kreis"]) for e in l], [
            (5718129, "Schmiererei", "2026-12-29", "Bernau bei Berlin", "Barnim"), (5718120, "PKW vs. Fahrrad", "2026-12-29", "Frankfurt (Oder)", "Frankfurt (Oder)"),
            (5718110, "Brand", "2026-12-29", "Glienicke/Nordbahn", "Oberhavel")])
        m = sources.parse_polizei_bb_meldung(self._meldung("Pkw in Brand gesetzt", "Glienicke/Nordbahn", "Ein Renault an der Oranienburger Chaussee brannte."))
        self.assertEqual((m["titel"], m["datum"], m["text"]), ("Pkw in Brand gesetzt", "2026-12-11", "Ein Renault an der Oranienburger Chaussee brannte."))
        self.assertIn("Glienicke/Nordbahn", m["ort"])

    def test_polizei_auswahl_marke_und_nachholen(self):
        src = dict(self._src("polizei_bb"), start_urls=["https://polizei.brandenburg.de/pressemeldung/alt/100"])
        u = "https://polizei.brandenburg.de/pressemeldung/m-/%d"
        pages = {self.PB: self._polizei((509, "Schmiererei", "Bernau", "Barnim"), (508, "Einbruch", "Mühlenbecker Land", "Oberhavel")),
                 self.PB + "/2": self._polizei((507, "Unfall", "Oranienburg", "Oberhavel"), (506, "Brand", "Glienicke/Nordbahn", "Oberhavel")),
                 u % 508: self._meldung("Einbruch", "Mühlenbecker Land", "Täter drangen in ein Haus in Glienicke/Nordbahn ein."),
                 u % 507: self._meldung("Unfall", "Oranienburg", "In Oranienburg krachte es."),
                 "https://polizei.brandenburg.de/pressemeldung/alt/100": self._meldung("Alt", "Glienicke/Nordbahn", "Älterer Fall.")}
        seen = {}
        items, stats = sources.fetch_polizei_bb(src, self._ctx(pages, seen))
        self.assertEqual({i["titel"] for i in items}, {"Einbruch", "Alt"})  # 506 ist noch nicht abrufbar
        self.assertNotIn(u % 509, self.abgerufen)
        self.assertEqual((stats["offen"], seen["stand:polizei_bb"]["letzte"]), (1, 509))
        pages[u % 506] = self._meldung("Brand", "Glienicke/Nordbahn", "Ein Auto brannte.")
        items, _ = sources.fetch_polizei_bb(src, self._ctx(pages, seen))
        self.assertEqual([i["titel"] for i in items], ["Brand"])
        self.assertEqual(self.abgerufen, [self.PB, u % 506])  # nur erste Seite, nichts doppelt
        self.assertEqual(sources.fetch_polizei_bb(src, self._ctx(pages, seen))[0], [])

    def test_polizei_schutzabfrage_ist_ein_fehler(self):
        seen = {"stand:polizei_bb": {"letzte": 5, "t": "x", "kw": "x"}}
        with self.assertRaisesRegex(sources.netutil.FetchError, "Schutzabfrage"):
            sources.fetch_polizei_bb(self._src("polizei_bb"), self._ctx({self.PB: "<title>Captcha</title><h1>Bitte bestätigen</h1>"}, seen))
        self.assertEqual(seen["stand:polizei_bb"]["letzte"], 5)

    # ---- Feuerwehr, Landkreis, Dorfzeitung, Warnungen
    def test_feuerwehr(self):
        def e(nr, zeit, titel, text):
            return ('<div><div>2026</div><div>%s Uhr<a href="/einsaetze/ansicht/%d/x"><h3>%s</h3></a><p>%s</p></div><div><a href="/einsaetze/ansicht/%d/x"><img alt="Vorschaubild"></a></div></div>' % (zeit, nr, titel, text, nr))
        html = ('<ul><li>---<a href="/einsaetze/ansicht/3/x.html">27.12.2026 Nr.:144/2026 H:Öl-Land</a>---</li></ul><h1>Alle Einsätze</h1><h2>2026</h2><span>145 Einsätze</span>'
                + e(4, "29.12.2026 um 07:34", "Nr.:145/2026 H:Türnotöffnung", "Am 29.12.2026 gegen 07:34 Uhr wurden alle alarmiert ...") + e(3, "27.12.2026 um 09:46", "Nr.:144/2026 H:Öl-Land", "Am 27.12.2026 ...")
                + e(2, "21.09.2026 um 07:23", "Nr.:108/2026 H:Person auf Schiene", "x") + e(1, "17.11.2026 um 22:26", "Nr.:126/2026 B:Gebäude Groß", "") + e(0, "01.01.2025 um 10:00", "Nr.:1/2025 B:BMA", "alt"))
        src = self._src("feuerwehr_glienicke")
        items, stats = sources.fetch_feuerwehr(src, self._ctx({src["listing_url"]: html}))
        self.assertEqual([(i["titel"], i["datum"]) for i in items], [("Feuerwehr Glienicke: Türnotöffnung", "2026-12-29"), ("Feuerwehr Glienicke: Ölspur", "2026-12-27"), ("Feuerwehr Glienicke: Alarm Gebäudebrand", "2026-11-17")])
        self.assertEqual(items[0]["text"], "Am 29.12.2026 gegen 07:34 Uhr wurden alle alarmiert ...")
        self.assertIn("22:26", items[2]["text"])
        self.assertEqual(stats["gefunden"], 5)

    def test_feuerwehr_steht_an_der_wache(self):
        import geo
        src, w = self._src("feuerwehr_glienicke"), CONFIG["glienicke"]
        self.assertEqual(geo._abstand_m(src["fester_ort"]["lat"], src["fester_ort"]["lng"], w["grenze"]), 0.0)
        raw = {"uid": "1", "titel": "Feuerwehr Glienicke: Ölspur", "text": "Am 27.12.2026 wurde alarmiert.", "url": "u", "datum": "2026-12-27"}
        g = Geocoder("/x", "t", CONFIG["frohnau"]["bbox"], delay=0, fetch_json=lambda u: [{"lat": "52.6335", "lon": "13.3290"}])
        m = collect.build_item(src, raw, g, CONFIG, "2026-12-27T12:00:00Z")
        self.assertEqual((m["lat"], m["lng"], "ort_offen" in m), (52.634197, 13.313806, False))
        self.assertIn("Einsatzort nicht genannt", m["ort"])
        m = collect.build_item(src, dict(raw, text="Ölspur in der Beethovenstraße."), g, CONFIG, "2026-12-27T12:00:00Z")  # Straße genannt: dort zeigen
        self.assertEqual((m["ort"], m["lat"]), ("Beethovenstraße", 52.6335))

    def test_landkreis_navigation_zaehlt_nicht(self):
        src = self._src("oberhavel_presse")
        base = "https://www.oberhavel.de/Quicknavigation/Presse/Pressemitteilungen/"

        def karte(fid, tag, titel):
            u = "/Quicknavigation/Presse/Pressemitteilungen/%s.php?object=tx,2244.1.1&amp;ModID=7&amp;FID=2244.%s.1&amp;NavID=2244.87" % (fid, fid)
            return ('<article><a href="{u}"><img alt="Bild"><span>© Landkreis Oberhavel</span></a><div><span>\uf073</span> <span>Datum:</span> {d}</div><p><a href="{u}">{t}</a></p>'
                    '<a href="#nr">Textanriss überspringen</a><p><a href="{u}">Kurzer Anriss. Mehr</a></p></article>').format(u=u, d=tag, t=titel)
        seite = ('<nav><a href="/x">Glienicke/Nordbahn</a></nav><div><span>\uf073</span> Datum: 03.12.2026</div><h1>T</h1><p>%s</p><a href="#start">\uf062 nach oben</a><a>zurück</a><nav>Glienicke/Nordbahn</nav>')
        voll = lambda f: base + "%s.php?object=tx,2244.1.1&ModID=7&FID=2244.%s.1&NavID=2244.87" % (f, f)
        pages = {src["listing_url"]: karte("1", "03.12.2026", "Busverkehr") + karte("2", "01.12.2026", "Schule"), voll("1"): seite % "Kürzungen im Kreis.", voll("2"): seite % "Neubau in Glienicke/Nordbahn."}
        seen = {}
        items, stats = sources.fetch_oberhavel(src, self._ctx(pages, seen))
        self.assertEqual([(i["titel"], i["datum"], i["text"].split("\n")[-1]) for i in items], [("Schule", "2026-12-01", "Neubau in Glienicke/Nordbahn.")])
        self.assertEqual((stats["gefunden"], stats["geladen"]), (2, 2))
        self.assertEqual(sources.fetch_oberhavel(src, self._ctx(pages, seen))[1]["geladen"], 0)

    def test_dorfzeitung_nur_mit_schlagwort(self):
        src = self._src("dorfzeitung_glienicke")
        it = '<item><title>%s</title><link>https://d.test/%s</link><pubDate>Wed, 02 Dec 2026 09:00:00 +0000</pubDate>%s<description>Karten auch in Glienicke/Nordbahn.</description></item>'
        feed = '<rss version="2.0"><channel>%s%s</channel></rss>' % (it % ("Bau", 1, "<category>B96</category><category>Glienicke/Nordbahn</category>"), it % ("Konzert", 2, "<category>Frohnau</category>"))
        items, _ = sources.fetch_wordpress(src, self._ctx({src["feed_url"]: feed}))
        self.assertEqual([(i["titel"], i["orte"]) for i in items], [("Bau", ["glienicke"])])

    def test_gleiche_warnung_nur_einmal(self):
        w = [{"id": "dwd.1", "sent": "2026-12-27T10:00:00+01:00", "i18nTitle": {"de": "Sturmböen"}, "payload": {"data": {"msgType": "Alert"}}}]
        with tempfile.TemporaryDirectory() as tmp:
            cfg = json.loads(json.dumps(CONFIG))
            cfg["sources"] = [s for s in cfg["sources"] if s["id"] in ("nina", "nina_ohv")]
            fabrik = lambda c, seen: sources.Context(c, seen, http_json=lambda u: w, now=NOW)
            for _ in range(2):
                collect.run(cfg, tmp, os.path.join(tmp, "s"), geocode=False, ctx_factory=fabrik, now=NOW)
                m = collect.load_json(os.path.join(tmp, "meldungen.json"), {})["meldungen"]
                self.assertEqual([x["orte"] for x in m], [["frohnau", "glienicke", "hermsdorf"]])

    def test_kartensuche_wird_nachgeholt(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = json.loads(json.dumps(CONFIG))
            cfg["sources"] = [s for s in cfg["sources"] if s["id"] == "polizei_bb"]
            u = cfg["sources"][0]["start_urls"][0]
            pages = {self.PB: self._polizei((1, "X", "Bernau", "Barnim")), u: self._meldung("Einbruch", "Glienicke/Nordbahn", "Tatort: Beethovenstraße.")}

            def lauf(n, now):
                g = Geocoder(os.path.join(tmp, "g.json"), "t", CONFIG["frohnau"]["bbox"], max_calls=n, delay=0, fetch_json=lambda q: [{"lat": "52.6335", "lon": "13.3290"}])
                collect.run(cfg, tmp, os.path.join(tmp, "s"), ctx_factory=lambda c, seen: self._ctx(pages, seen), geocoder=g, now=now)
                return collect.load_json(os.path.join(tmp, "meldungen.json"), {})["meldungen"][0]
            self.assertTrue(lauf(0, NOW)["ort_offen"])
            m = lauf(5, NOW)
            self.assertEqual((m["ort"], m["lat"], "ort_offen" in m), ("Beethovenstraße", 52.6335, False))

    def test_telefon(self):
        self.assertEqual(sources._osm_tel("+49 33056 12345"), "033056 12345")


class NachbarBaustellenTests(unittest.TestCase):
    SRC = {s["id"]: dict(s, pause_s=0) for s in CONFIG["sources"]}
    JETZT = datetime(2027, 1, 1, 14, 0, tzinfo=timezone.utc)
    BASIS = "https://hohen-neuendorf.de/de/stadt-leben/aktuelles/"

    class Geo:
        def __init__(self, treffer=()):
            self.treffer, self.fragen = treffer, []

        def lookup(self, query, bbox=None):
            self.fragen.append(query)
            return {"lat": 52.67, "lng": 13.27} if any(t in query for t in self.treffer) else None

    def _ctx(self, pages, seen):
        def holen(u):
            self.abgerufen.append(u)
            if u not in pages:
                raise sources.netutil.FetchError("HTTP 404")
            return pages[u]
        self.abgerufen = []
        return sources.Context(json.loads(json.dumps(CONFIG)), seen, http_text=holen, http_json=holen, now=self.JETZT)

    def _liste(self, *eintraege):
        return "<a href='/de'>Start</a>" + "".join('<div class="views-row"><span>%s</span><div><a href="/de/stadt-leben/aktuelles/%s">%s</a></div></div>' % e for e in eintraege) \
            + '<aside><a href="/de/stadt-leben/aktuelles/nebenan">Sperrung nebenan</a></aside>'

    def test_hohen_neuendorf(self):
        src = self.SRC["hohen_neuendorf"]
        seite = '<article><h1>EÜ Hennigsdorfer Str.: Nächtliche Sperrungen</h1><p><em>(9. Dezember 2026)</em></p><p>Halbseitige Sperrungen an der Bahnbrücke in der Hennigsdorfer Straße finden vom 15. Februar bis 30. April 2027 statt.</p></article><aside>Grußwort</aside>'
        pages = {src["listing_url"]: self._liste(("28.12.2026", "platz", "Bauarbeiten um den Maria-Weber-Platz"), ("23.12.2026", "gruss", "Grußwort zum Jahreswechsel"),
                                                 ("09.12.2026", "eu", "EÜ Hennigsdorfer Str.: Nächtliche Sperrungen"), ("01.05.2026", "alt", "Sperrung im Mai")),
                 self.BASIS + "platz": "<article><h1>x</h1><p>Die Triftstraße bleibt bis 31. März 2027 gesperrt.</p></article>", self.BASIS + "eu": seite}
        seen = {}
        items, stats = sources.fetch_gemeinde_baustellen(src, self._ctx(pages, seen))
        self.assertEqual([i["url"].rsplit("/", 1)[1] for i in items], ["platz", "eu"])
        self.assertEqual((stats["gefunden"], stats["relevant"], items[1]["datum"]), (4, 2, "2026-12-09"))
        self.assertTrue(items[1]["text"].startswith("Halbseitige Sperrungen"))
        self.assertNotIn("Grußwort", items[1]["text"])
        geo_ = self.Geo(("Hennigsdorfer",))
        fertig = collect.build_item(src, items[1], geo_, CONFIG, "x")
        self.assertEqual((fertig["ort"], fertig["laeuft_bis"], fertig["kategorie"], fertig["orte"]), ("Hennigsdorfer Straße, Hohen Neuendorf", "2027-04-30", "verkehr", ["frohnau", "glienicke"]))
        self.assertNotIn("termine", fertig)
        self.assertFalse([f for f in geo_.fragen if "Frohnau" in f])
        fertig = collect.build_item(src, items[0], self.Geo(("Oranienburger",)), CONFIG, "x")  # Straße unbekannt: am Rathaus, mit Hinweis
        self.assertEqual((fertig["ort"], fertig["laeuft_bis"]), ("Hohen Neuendorf (genaue Stelle im Artikel)", "2027-03-31"))
        self.assertEqual(sources.fetch_gemeinde_baustellen(src, self._ctx(pages, seen))[0], [])
        self.assertEqual(len(self.abgerufen), 1)
        pages[src["listing_url"]] = pages[src["listing_url"]].replace("28.12.2026", "30.12.2026")  # fortgeschriebener Artikel
        neu = sources.fetch_gemeinde_baustellen(src, self._ctx(pages, seen))[0]
        self.assertEqual([(i["uid"], i["datum"]) for i in neu], [(self.BASIS + "platz", "2026-12-30")])
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_gemeinde_baustellen(src, self._ctx({src["listing_url"]: "<html>umgebaut</html>"}, {}))

    def test_muehlenbecker_land(self):
        src = self.SRC["muehlenbecker_land"]

        def item(titel, text, tag, nr):
            return "<item><pubDate>%s</pubDate><title><![CDATA[ %s ]]></title><link>https://www.muehlenbecker-land.de/index.php?id=24&amp;publish[id]=%d</link><description><![CDATA[ <img src='x.jpg' /> ]]><![CDATA[ <p>%s</p> ]]></description></item>" % (tag, titel, nr, text)
        feed = '<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>%s</channel></rss>' % "".join([
            item("Rückkehr zur eigenständigen Bauverwaltung", "Ende des Pilotprojekts.", "Mon, 21 Dec 2026 11:16:00 +0100", 1),
            item("Hermsdorfer Straße: Endspurt trotz mancher Hindernisse", "Die Ausbauarbeiten in der Hermsdorfer Stra&szlig;e sind vorangekommen.", "Thu, 3 Dec 2026 11:34:00 +0100", 2)])
        items, stats = sources.fetch_gemeinde_baustellen(src, self._ctx({src["feed_url"]: feed}, {}))
        self.assertEqual([i["titel"] for i in items], ["Hermsdorfer Straße: Endspurt trotz mancher Hindernisse"])
        self.assertEqual((stats["gefunden"], items[0]["datum"][:10]), (2, "2026-12-03"))
        fertig = collect.build_item(src, items[0], self.Geo(("Hermsdorfer",)), CONFIG, "x")
        self.assertEqual((fertig["ort"], fertig["orte"]), ("Hermsdorfer Straße, Mühlenbecker Land", ["glienicke"]))

    @staticmethod
    def _bau(nr, titel, kopf, lat, grund="Brückenprüfung", lage="A111: zwischen AS Stolpe und AS Hennigsdorf"):
        return {"identifier": nr + "--vi-bs.1", "title": titel, "isBlocked": "false", "description": kopf + ["", lage, "", grund],
                "geometry": {"type": "LineString", "coordinates": [[13.245, lat], [13.246, lat + 0.001]]}}

    def test_autobahn(self):
        src = self.SRC["autobahn"]
        kurz = ["Die Baustelle ist zu folgenden Zeiträumen gültig:", "07.01.27 20:00 bis zum 08.01.27 05:00 Uhr."]
        lang = ["Zeitraum dieser Bauphase:", "Beginn: 07.12.26 um 08:00 Uhr", "Ende: 31.03.27 um 16:00 Uhr", "(Ende der Gesamtmaßnahme: 30.04.27)"]
        pages = {u: {"roadworks": []} if u.endswith("roadworks") else {"closure": []} for u in src["api_urls"]}
        pages[src["api_urls"][0]] = {"roadworks": [
            self._bau("1", "A111 | Stolpe - Hennigsdorf", kurz, 52.645), self._bau("1", "A111 | Hennigsdorf - Stolpe", kurz, 52.645, lage="Gegenrichtung"),
            self._bau("2", "A111 | Stolpe - Hennigsdorf", lang, 52.645, "Fahrbahn"), self._bau("3", "A111 | Seidelstraße", lang, 52.57),
            self._bau("4", "A111 | Stolpe", ["Beginn: 07.11.26", "Ende: 07.12.26"], 52.645)]}
        pages[src["api_urls"][1]] = {"closure": [self._bau("5", "A111 | Stolpe", ["01.01.27 von 08:00 bis 16:00 Uhr"], 52.645, "Ölspur")]}
        items, stats = sources.fetch_autobahn(src, self._ctx(pages, {}))
        self.assertEqual([i["titel"] for i in items], ["Geplant: A111 Stolpe - Hennigsdorf – Brückenprüfung", "A111 Stolpe - Hennigsdorf – Fahrbahn", "Sperrung A111 Stolpe – Ölspur"])
        self.assertEqual([(i["datum"], i["laeuft_bis"]) for i in items], [("2027-01-01", None), ("2026-12-07", "2027-03-31"), ("2027-01-01", "2027-01-01")])
        self.assertIn("07.01.27 20:00 bis zum 08.01.27 05:00 Uhr", items[0]["text"])
        self.assertIn("Gegenrichtung", items[0]["text"])
        self.assertEqual((stats["gefunden"], stats["relevant"]), (6, 3))
        pages[src["api_urls"][2]] = {"error": "x"}
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_autobahn(src, self._ctx(pages, {}))


class BaustellenBrandenburgTests(unittest.TestCase):
    SRC = next(s for s in CONFIG["sources"] if s["id"] == "baustellen_bb")

    @staticmethod
    def _f(nr, strasse, ort, beginn, ende, text, *punkte):
        return {"type": "Feature", "id": "baustelleninfo_1", "geometry": {"type": "LineString", "coordinates": [[b, a] for a, b in punkte]}, "properties": {
            "ID": nr, "Art": "Bauabschnitt", "Baustellen_Beginn": beginn, "Baustellen_Ende": ende, "Ortsangabe": ort, "Straßenummner": strasse, "Laenge_m": 20,
            "Verkehrsinformation": text, "Status_Fahrstreifen": "Fahrstreifen offen in positive Richtung", "Zeitstempel": "2026-12-01"}}

    def _lauf(self, *features):
        self.urls = []

        def http_json(u):
            self.urls.append(u)
            return {"type": "FeatureCollection", "numberMatched": len(features), "features": list(features)}
        return sources.fetch_baustellen_bb(self.SRC, sources.Context(json.loads(json.dumps(CONFIG)), {}, http_json=http_json, now=NOW))

    def test_umkreis_zusammenfassen_und_orte(self):
        b96, hn, weit = (52.6365, 13.3065), (52.6480, 13.3150), (52.70, 13.33)
        items, stats = self._lauf(
            self._f("26_1", "B96", "Glienicke/Nordbahn (Oberhavel) 20 m.", "2026-12-01", "2027-01-31", "Kabelarbeiten\nHalbseitige Sperrung =&gt; Ampel", b96),
            self._f("26_2", "B96", "Glienicke/Nordbahn (Oberhavel) 30 m.", "2026-12-05", "2027-02-15", "Kabelarbeiten\nHalbseitige Sperrung =&gt; Ampel", (52.6400, 13.3040)),
            self._f("LS/1_1", "L30", "Mühlenbecker Land (Oberhavel) 140 m.", "2027-02-01", "2027-02-15", "Baugrunduntersuchung", hn),
            self._f("9_1", "L21", "Mühlenbecker Land (Oberhavel) 10 m.", "2026-12-01", "2027-02-15", "Zu weit weg", weit),
            self._f("8_1", "L30", "Glienicke/Nordbahn (Oberhavel)", "2026-10-01", "2026-12-20", "Schon vorbei", hn),
            self._f("7_1", "L30", "Glienicke/Nordbahn (Oberhavel)", "2027-06-01", "2027-07-20", "Noch lange hin", hn),
            self._f("6_1", "K6501", "Glienicke/Nordbahn (Oberhavel) 5 m.", "2026-11-01", "2999-12-31", "Dauerhafte Engstelle", hn))
        self.assertEqual([i["titel"] for i in items], ["B96: Kabelarbeiten", "Geplant: L30: Baugrunduntersuchung", "K6501: Dauerhafte Engstelle"])
        a, plan, offen = items
        self.assertEqual((a["datum"], a["laeuft_bis"], a["ort"], a["orte"]), ("2026-12-01", "2027-02-15", "B96, Glienicke/Nordbahn", ["frohnau", "glienicke"]))
        self.assertEqual(a["text"], "Seit 01.12.2026, voraussichtlich bis 15.02.2027. Halbseitige Sperrung → Ampel")
        self.assertEqual((plan["laeuft_bis"], plan["orte"], plan["ort"]), (None, ["frohnau", "glienicke"], "L30, Mühlenbecker Land"))
        self.assertTrue(plan["text"].startswith("Geplant ab 01.02.2027, voraussichtlich bis 15.02.2027."))
        self.assertEqual(offen["laeuft_bis"], None)
        self.assertIn("Ende offen", offen["text"])
        self.assertEqual((stats["gefunden"], stats["relevant"]), (7, 3))
        west, sued, ost, nord = map(float, re.search(r"bbox=([^&]+)", self.urls[0]).group(1).replace("%2C", ",").split(","))
        self.assertTrue(west < 13.28 and sued < 52.605 and ost > 13.38 and nord > 52.66)

    def test_nichts_gemeldet_ist_kein_fehler_kaputtes_format_schon(self):
        self.assertEqual(self._lauf()[0], [])
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_baustellen_bb(self.SRC, sources.Context(json.loads(json.dumps(CONFIG)), {}, http_json=lambda u: {"title": "Fehler"}, now=NOW))

    def test_im_lauf(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = json.loads(json.dumps(CONFIG))
            cfg["sources"] = [dict(self.SRC, min_interval_minutes=0)]
            fs = [self._f("26_1", "L30", "Glienicke/Nordbahn (Oberhavel) 20 m.", "2026-12-01", "2027-01-31", "Leitungsbau", (52.6365, 13.3200))]

            def lauf(antwort):
                collect.run(cfg, tmp, os.path.join(tmp, "s"), geocode=False, now=NOW, ctx_factory=lambda c, seen: sources.Context(c, seen, http_json=antwort, now=NOW))
                return collect.load_json(os.path.join(tmp, "meldungen.json"), {})["meldungen"]
            m = lauf(lambda u: {"features": fs})
            self.assertEqual([(x["kategorie"], x["laeuft_bis"], x["orte"], x["lat"]) for x in m], [("verkehr", "2027-01-31", ["glienicke"], 52.6365)])

            def tot(u):
                raise sources.netutil.FetchError("HTTP 503")
            self.assertEqual(len(lauf(tot)), 1)  # Ausfall: Bestand bleibt
            self.assertEqual(lauf(lambda u: {"features": []}), [])  # Baustelle beendet


class HaltestellenTests(unittest.TestCase):
    ORTE = ["frohnau", "hermsdorf", "glienicke"]
    SRC = next(s for s in CONFIG["sources"] if s["id"] == "haltestellen")

    @staticmethod
    def _halt(nr, name, lat, lng, linien, bahn=False):
        lage = {"type": "location", "latitude": lat, "longitude": lng}
        return {"type": "stop", "id": "30" + nr[-3:], "name": name, "location": dict(lage, latitude=lat + 0.0003), "products": {"suburban": bahn, "bus": not bahn},
                "station": {"type": "station", "id": nr, "name": name, "location": lage, "products": {"suburban": bahn, "bus": not bahn}}, "lines": [{"name": l} for l in linien]}

    def _alle(self):
        return [self._halt("900092201", "S Frohnau (Berlin)", 52.632309, 13.290443, ["S1", "S1", "S1"], True),
                self._halt("900093201", "S Hermsdorf (Berlin)", 52.617333, 13.307757, ["S85", "S1"], True),
                self._halt("900093203", "Hermsdorfer Damm/Berliner Str. (Berlin)", 52.621909, 13.312997, ["N20", "806", "220", "N25", "326"]),
                self._halt("900200503", "Glienicke/Nordbahn, Sportplatzweg", 52.634862, 13.323164, ["810", "806"]),
                self._halt("900099999", "Weit weg (Berlin)", 52.59, 13.285, ["1"])]

    def _ctx(self, http_json):
        return sources.Context(json.loads(json.dumps(CONFIG)), {}, http_json=http_json, now=NOW)

    def test_raster_deckt_alle_orte_ab(self):
        import geo
        punkte = sources.haltestellen_raster(CONFIG, self.ORTE)
        self.assertLess(len(punkte), 60)  # der Dienst erlaubt 100 Anfragen pro Minute
        for o in self.ORTE:
            b, n = CONFIG[o]["bbox"], 25
            for i in range(n + 1):
                for j in range(n + 1):
                    lat, lng = b["south"] + (b["north"] - b["south"]) * i / n, b["west"] + (b["east"] - b["west"]) * j / n
                    if geo._abstand_m(lat, lng, CONFIG[o]["grenze"]) > 0:
                        continue
                    self.assertTrue(any(((lat - p[0]) * 111200) ** 2 + ((lng - p[1]) * 67600) ** 2 <= (sources.UMKREIS_M - 50) ** 2 for p in punkte), (o, lat, lng))

    def test_haltestellen(self):
        ctx = self._ctx(lambda u: self._alle())
        items, stats = sources.fetch_haltestellen(self.SRC, ctx)
        h = {x["id"]: x for x in ctx.haltestellen}
        self.assertEqual((items, stats["gefunden"], len(h)), ([], 4, 4))
        self.assertEqual((h["900092201"]["name"], h["900092201"]["linien"], h["900092201"]["bahn"], h["900092201"]["orte"]), ("S Frohnau", ["S1"], True, ["frohnau"]))
        self.assertEqual((h["900200503"]["name"], h["900200503"]["orte"], h["900200503"]["lat"], h["900200503"]["bahn"]), ("Sportplatzweg", ["glienicke"], 52.634862, False))
        self.assertEqual(h["900093203"]["linien"], ["220", "326", "806", "N20", "N25"])

    def test_ausfall_behaelt_alte_liste_und_nutzt_ausweichdienst(self):
        zaehler = []

        def teils(u):
            zaehler.append(u)
            if "vbb" in u and len(zaehler) > 3:
                raise sources.netutil.FetchError("HTTP 503 (%s)" % u)
            return self._alle()
        ctx = self._ctx(teils)
        self.assertEqual(sources.fetch_haltestellen(self.SRC, ctx)[1]["dienst"], "v6.bvg.transport.rest")

        def tot(u):
            raise sources.netutil.FetchError("HTTP 503 (%s)" % u)
        for antwort in (tot, lambda u: [], lambda u: {"error": True}, lambda u: self._alle()[:2]):
            ctx = self._ctx(antwort)
            with self.assertRaises(sources.netutil.FetchError):
                sources.fetch_haltestellen(self.SRC, ctx)
            self.assertIsNone(ctx.haltestellen)

    def test_datei_wird_geschrieben_und_bleibt_bei_ausfall(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = json.loads(json.dumps(CONFIG))
            cfg["sources"] = [dict(self.SRC, min_interval_minutes=0)]

            def lauf(antwort):
                collect.run(cfg, tmp, os.path.join(tmp, "s"), geocode=False, now=NOW, ctx_factory=lambda c, seen: self._ctx(antwort))
                return collect.load_json(os.path.join(tmp, "haltestellen.json"), {})["haltestellen"]
            self.assertEqual(len(lauf(lambda u: self._alle())), 4)
            self.assertEqual(len(lauf(lambda u: [])), 4)


class VereineKulturTests(unittest.TestCase):
    """Museum, VfB Hermsdorf, SV Glienicke, BVV und S-Bahn Hermsdorf (Seitenaufbau vom 30.12.2026, Inhalte erfunden)."""
    MUSEUM = """<main><h2>Kulturkalender</h2>%s<a href="#">Alle anzeigen</a></main>"""

    @staticmethod
    def karte(art, haus, zeit, slug, titel, tag="div"):
        return ('<div class="card"><figure></figure><div><{t}>%s</{t}><{t}>%s</{t}><{t}>%s</{t}></div><p><a href="https://museum-reinickendorf.de/termine/%s/">%s</a></p></div>'
                % (art, haus, zeit, slug, titel)).replace("{t}", tag)

    class Geo:
        calls, max_calls = 0, 20

        def __init__(self):
            self.fragen = []

        def lookup(self, query, bbox=None):
            self.fragen.append(query)
            return {"lat": 52.62, "lng": 13.31} if "35" in query or "Ried 1" in query or "64a" in query or "Seebad" in query else None

    def _src(self, sid):
        return json.loads(json.dumps(next(s for s in CONFIG["sources"] if s["id"] == sid)))

    def _ctx(self, pages, seen=None):
        def hole(url):
            if url not in pages:
                raise sources.netutil.FetchError("HTTP 404 (%s)" % url)
            return pages[url]
        return sources.Context(json.loads(json.dumps(CONFIG)), seen if seen is not None else {}, http_text=hole, http_json=hole, now=NOW)

    def _museum(self, tag):
        k = [self.karte("Workshop", "Museum Reinickendorf", "%02d.01.2027, 15:00–16:30 Uhr" % t, "naehen-%d" % t, "Nähen +++ dienstags 15-16.30 Uhr +++", tag) for t in (5, 12, 19, 26)]
        k += [self.karte("Thematischer Spaziergang", "Unterwegs in Reinickendorf", "28.01.2027, 15:00–16:30 Uhr", "fliess", "Spaziergang am Fließ", tag),
              self.karte("Ausstellung", "GalerieETAGE, Museum Reinickendorf", "17.02.2027–16.05.2027", "galerie", "Schau in der Galerie", tag),
              self.karte("Ausstellung", "Museum Reinickendorf", "14.10.2026–31.01.2027", "schau", "Schau im Museum", tag),
              self.karte("Führung, Museumsführung", "Museum Reinickendorf", "14.02.2027, 14:00–15:00 Uhr", "rundgang", "Rundgang Zeltinger Platz", tag),
              self.karte("Vortrag", "Museum Reinickendorf", "02.12.2026, 18:30 Uhr", "alt", "Vergangener Vortrag", tag)]
        src = self._src("museum_reinickendorf")
        return src, sources.fetch_museum(src, self._ctx({src["listing_url"]: self.MUSEUM % "".join(k)}))

    def test_museum(self):
        for tag in ("div", "span"):  # Angaben als eigene Zeilen oder ohne Zwischenraum hintereinander
            src, (items, stats) = self._museum(tag)
            self.assertEqual([i["titel"] for i in items], ["Schau im Museum", "Nähen", "Nähen", "Nähen", "Rundgang Zeltinger Platz"], tag)
            self.assertEqual((stats["gefunden"], stats["ausgeblendet"]), (9, 3))
            self.assertEqual(items[0]["termine"], ["2027-01-31"])  # läuft schon: Ende zählt
            self.assertIn("bis 31.01.2027", items[0]["text"])
            self.assertEqual((items[1]["termine"], items[1]["termin_zeit"]), (["2027-01-05"], "15:00–16:30"))
            geo = self.Geo()
            m = collect.build_item(src, items[-1], geo, CONFIG, "2026-12-27T12:00:00Z")
            self.assertEqual((m["ort"], m["lat"], m["orte"]), ("Museum Reinickendorf, Alt-Hermsdorf 35", 52.62, ["hermsdorf"]))
            self.assertEqual(geo.fragen, ["Alt-Hermsdorf 35, 13467 Berlin"])  # Straße im Titel ist nur Thema

    def test_museum_umgebaut_ist_ein_fehler(self):
        src = self._src("museum_reinickendorf")
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_museum(src, self._ctx({src["listing_url"]: "<main>neu</main>"}))

    def test_vereinskalender(self):
        src = self._src("vfb_hermsdorf_termine")

        def ev(i, titel, start, ende, **kw):
            return dict({"id": i, "title": titel, "url": "https://x.test/%d/" % i, "start_date": start, "end_date": ende, "all_day": False, "venue": [], "description": ""}, **kw)
        data = {"events": [ev(1, "Empfang", "2027-01-17 11:00:00", "2027-01-17 11:00:00"),
                           ev(2, "Show &#8220;Hope&#8221;", "2027-01-24 00:00:00", "2027-01-24 23:59:59", all_day=True, venue={"venue": "Große Arena Berlin"}),
                           ev(3, "Turnier &#8220;Fließ&#8221;", "2026-12-26 09:00:00", "2026-12-28 18:00:00", venue={"venue": "Halle", "address": "Seebadstraße 1", "zip": "13467"}),
                           ev(4, "Vorbei", "2026-12-01 09:00:00", "2026-12-01 18:00:00")]}
        items, stats = sources.fetch_tribe_events(src, self._ctx({src["api_url"]: data}))
        self.assertEqual([(i["titel"], i["termine"], i["termin_zeit"]) for i in items],
                         [("Empfang", ["2027-01-17"], "11:00"), ("Turnier “Fließ”", ["2026-12-27"], "09:00")])
        self.assertEqual(stats["ausgeblendet"], 1)
        orte = [collect.build_item(src, i, self.Geo(), CONFIG, "2026-12-27T12:00:00Z")["ort"] for i in items]
        self.assertEqual(orte, ["VfB Hermsdorf, Am Ried 1", "Seebadstraße 1"])
        self.assertEqual(sources.fetch_tribe_events(src, self._ctx({src["api_url"]: {"events": []}}))[0], [])
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_tribe_events(src, self._ctx({src["api_url"]: {"code": "x"}}))

    @staticmethod
    def feed(*eintraege):
        return '<?xml version="1.0"?><rss version="2.0"><channel>%s</channel></rss>' % "".join(
            "<item><title>%s</title><link>https://v.test/%d</link><pubDate>Sat, 05 Dec 2026 11:00:00 +0000</pubDate>%s<description>%s</description></item>"
            % (t, n, "".join("<category>%s</category>" % c for c in cats), text) for n, (t, cats, text) in enumerate(eintraege))

    def test_vereinsnachrichten(self):
        src = self._src("vfb_hermsdorf")
        feed = self.feed(("✷ Frohe Weihnachten! ✷", [], "x"), ("Wir nehmen Abschied von N. N.", [], "x"), ("Verabschiedung der Trainerin", [], "Danke."),
                         ("Neue Hecke", ["Fußball"], "Pflanzung an der Seebadstraße."))
        items, stats = sources.fetch_wordpress(src, self._ctx({src["feed_url"]: feed}))
        self.assertEqual([i["titel"] for i in items], ["Verabschiedung der Trainerin", "Neue Hecke"])
        self.assertEqual(stats["ausgeblendet"], 2)
        self.assertEqual([collect.build_item(src, i, self.Geo(), CONFIG, "x")["ort"] for i in items], ["VfB Hermsdorf, Am Ried 1", "Seebadstraße"])
        blind = self.feed(("Scheine sammeln", [], "Lorem ipsum dolor sit amet"))
        self.assertEqual(sources.fetch_wordpress(src, self._ctx({src["feed_url"]: blind}))[0], [])
        src = self._src("sv_glienicke")
        feed = self.feed(("Start in die Saison", ["Volleyball", "Wettkampf"], "x"), ("Einladung zum Singen", [], "Am 12. Dezember 2026 ab 17 Uhr."),
                         ("Versammlung", [], "Termine: 01.01.2027 Grillen, 05.06.2027 Sportfest"), ("Weihnachtsgruß 2026", [], "x"))
        items, _ = sources.fetch_wordpress(src, self._ctx({src["feed_url"]: feed}))
        fertig = [collect.build_item(src, i, self.Geo(), CONFIG, "x") for i in items]
        self.assertEqual([(m["titel"], m.get("termine")) for m in fertig], [("Einladung zum Singen", ["2026-12-12"]), ("Versammlung", None)])
        self.assertTrue(all(m["ort"].startswith("SV Glienicke") and m["orte"] == ["glienicke"] for m in fertig))

    def test_ausgeschlossenes_verschwindet_aus_dem_bestand(self):
        cfg = json.loads(json.dumps(CONFIG))
        cfg["sources"] = [self._src("vfb_hermsdorf")]
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        alt = [{"id": "vfb_hermsdorf:%d" % n, "quelle": "vfb_hermsdorf", "titel": t, "text": x, "url": "https://v.test/%d" % n, "datum": "2026-12-01", "kategorie": "oeffentlich",
                "ort": "Hermsdorf", "lat": None, "lng": None, "orte": ["hermsdorf"]} for n, (t, x) in enumerate([("Scheine", "Lorem ipsum dolor"), ("Hecke", "Gepflanzt.")])]
        with open(os.path.join(tmp, "meldungen.json"), "w", encoding="utf-8") as fh:
            json.dump({"meldungen": alt}, fh)

        class Geo(self.Geo):
            def save(self):
                pass
        collect.run(cfg, tmp, tmp, ctx_factory=lambda c, s: self._ctx({}), geocoder=Geo(), now=NOW)
        self.assertEqual([m["titel"] for m in collect.load_json(os.path.join(tmp, "meldungen.json"), {})["meldungen"]], ["Hecke"])

    def test_bvv(self):
        src = self._src("bvv")
        b = "ba-reinickendorf/politik-und-verwaltung/bezirksverordnetenversammlung/"
        liste = ('<p>21. Dezember 2026 – <a href="/%sartikel.3.php">Verabschiedung</a></p><p>02.&nbsp;Dezember 2026 &ndash; <a href="%sartikel.2.php">Geld für den VfB</a></p>'
                 '<p>1. März 2026 – <strong><a class="x" href="/%sartikel.1.php">Neues aus Glienicke/Nordbahn</a></strong></p><p>Datenschutz <a href="/%sartikel.9.php">hier</a></p>' % (b, b, b, b))
        art = '<nav>Hermsdorf</nav><h1>Titel</h1><p><a href="#kontakt">Direkt zur Kontaktinformation</a></p><p>%s</p><h2>Kontakt</h2><p>Eichborndamm 215, Frohnau</p>'
        pages = {src["listing_url"]: liste, "https://www.berlin.de/%sartikel.3.php" % b: art % "Im Ratssaal.",
                 "https://www.berlin.de/%sartikel.2.php" % b: art % "Der VfB Hermsdorf bekommt Pflanzen Am Ried.", "https://www.berlin.de/%sartikel.1.php" % b: art % "Text."}
        seen = {}
        items, stats = sources.fetch_bvv(src, self._ctx(pages, seen))
        self.assertEqual([(i["titel"], i["datum"], i["orte"], i["text"]) for i in items],
                         [("Geld für den VfB", "2026-12-02", ["hermsdorf"], "Der VfB Hermsdorf bekommt Pflanzen Am Ried."),
                          ("Neues aus Glienicke/Nordbahn", "2026-03-01", ["glienicke"], "Text.")])
        self.assertEqual(stats, {"gefunden": 3, "geladen": 3, "relevant": 2})
        items, stats = sources.fetch_bvv(src, self._ctx(pages, seen))
        self.assertEqual((items, stats["geladen"], stats["relevant"]), ([], 0, 2))
        with self.assertRaises(sources.netutil.FetchError):
            sources.fetch_bvv(src, self._ctx({src["listing_url"]: "<p>leer</p>"}))

    def test_stoerung_an_beiden_bahnhoefen_erscheint_einmal(self):
        cfg = json.loads(json.dumps(CONFIG))
        cfg["sources"] = [s for s in cfg["sources"] if s["id"] in ("sbahn", "sbahn_hermsdorf")]
        self.assertEqual([s["api_urls"][0].split("/")[4] for s in cfg["sources"]], ["900093201", "900092201"])
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)

        def factory(c, seen):
            return sources.Context(c, seen, http_json=lambda u: json.loads(fixture("vbb_abfahrten.json")), now=NOW)

        class Geo(self.Geo):
            def save(self):
                pass
        for _ in range(2):  # zweiter Lauf darf den Bahnhof nicht doppelt anhängen
            collect.run(cfg, tmp, tmp, ctx_factory=factory, geocoder=Geo(), now=NOW)
            ms = collect.load_json(os.path.join(tmp, "meldungen.json"), {})["meldungen"]
            warn = [m for m in ms if m["titel"].startswith("S1: Zugausfälle")]
            self.assertEqual(len(warn), 1)
            self.assertEqual(warn[0]["orte"], ["frohnau", "hermsdorf"])
            self.assertEqual(warn[0]["text"].split(" · ")[0], "S-Bahnhof Frohnau, S-Bahnhof Hermsdorf")
            self.assertEqual(sorted(m["orte"][0] for m in ms if "fallen aus" in m["titel"]), ["frohnau", "hermsdorf"])


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "out")
        self.state = os.path.join(self.tmp, "state")
        pages = {
            "https://www.berlin.de/polizei/polizeimeldungen/": fixture("polizei_listing.html"),
            "https://www.berlin.de/polizei/polizeimeldungen/2026/pressemitteilung.9000001.php": fixture("polizei_article_frohnau.html"),
            "https://www.berlin.de/polizei/polizeimeldungen/2026/pressemitteilung.9000002.php": fixture("polizei_article_other.html"),
            "https://die-dorfzeitung.de/category/frohnau/feed/": fixture("dorfzeitung_feed.xml"),
            "https://www.berlin.de/land/kalender/index.php?c=9&date_start=27.12.2026&ls=0": fixture("kalender_liste.html"),
        }
        self.fetched = []

        def http_text(url):
            self.fetched.append(url)
            if url in pages:
                return pages[url]
            raise sources.netutil.FetchError("HTTP 404 (%s)" % url)

        def http_json(url):
            if "baustellen" in url:
                return json.loads(fixture("viz.json"))
            raise sources.netutil.FetchError("HTTP 404 (%s)" % url)

        self.ctx_factory = lambda cfg, seen: sources.Context(cfg, seen, http_text=http_text, http_json=http_json, now=NOW)

        def geo_json(url):
            if "Ludolfingerplatz" in url:
                return [{"lat": "52.6316", "lon": "13.2873"}]
            if "Zeltinger" in url:
                return [{"lat": "52.6300", "lon": "13.2862"}]
            if "S-Bahnhof" in url:
                return [{"lat": "52.6334", "lon": "13.2897"}]
            return []

        self.geocoder = Geocoder(os.path.join(self.state, "geocache.json"), "test", CONFIG["frohnau"]["bbox"],
                                 delay=0, fetch_json=geo_json)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_collect(self):
        return collect.run(CONFIG, self.out, self.state, ctx_factory=self.ctx_factory, geocoder=self.geocoder, now=NOW)

    def test_full_run(self):
        result = self.run_collect()
        data = collect.load_json(os.path.join(self.out, "meldungen.json"), {})
        by_source = {}
        for m in data["meldungen"]:
            by_source.setdefault(m["quelle"], []).append(m)
        # Polizei: nur die Meldung mit Frohnau-Bezug
        self.assertEqual(len(by_source["polizei"]), 1)
        pol = by_source["polizei"][0]
        self.assertEqual(pol["kategorie"], "polizei")
        self.assertEqual(pol["genauigkeit"], "adresse")
        self.assertAlmostEqual(pol["lat"], 52.6334)  # Landmarke S-Bahnhof Frohnau hat Vorrang
        # Dorfzeitung: beide Artikel, Kategorien aus Stichwörtern
        cats = {m["titel"]: m["kategorie"] for m in by_source["dorfzeitung"]}
        self.assertEqual(cats["Testartikel: Neubau am Ludolfingerplatz geplant"], "wohnen")
        self.assertEqual(cats["Testartikel: S-Bahn S1 fährt wieder"], "verkehr")
        neubau = [m for m in by_source["dorfzeitung"] if "Neubau" in m["titel"]][0]
        self.assertAlmostEqual(neubau["lat"], 52.6316)
        sbahn = [m for m in by_source["dorfzeitung"] if "S1" in m["titel"]][0]
        self.assertIsNone(sbahn["lat"])
        self.assertEqual(sbahn["genauigkeit"], "ortsteil")
        # VIZ
        self.assertEqual(len(by_source["viz"]), 1)
        self.assertEqual(by_source["viz"][0]["kategorie"], "verkehr")
        # Status: bezirksamt scheitert (404), deaktivierte Quellen bleiben deaktiviert
        status = {s["id"]: s for s in result["status"]}
        self.assertEqual(status["polizei"]["status"], "ok")
        self.assertEqual(status["bezirksamt"]["status"], "fehler")
        self.assertEqual(status["feuerwehr"]["status"], "deaktiviert")

    def test_kalender_wird_gedrosselt_und_behaelt_erste_sichtung(self):
        self.run_collect()
        data = collect.load_json(os.path.join(self.out, "meldungen.json"), {})
        kal = [m for m in data["meldungen"] if m["quelle"] == "kalender"]
        self.assertEqual(len(kal), 3)
        self.assertEqual(kal[0]["kategorie"], "oeffentlich")
        self.assertEqual(sorted(m["termine"][0] for m in kal), ["2027-01-08", "2027-01-15", "2027-01-22"])
        self.fetched.clear()
        result = self.run_collect()  # gleiche Zeit: Quelle ist frisch, wird übersprungen, Bestand bleibt
        self.assertFalse([u for u in self.fetched if "land/kalender" in u])
        again = collect.load_json(os.path.join(self.out, "meldungen.json"), {})
        self.assertEqual(len([m for m in again["meldungen"] if m["quelle"] == "kalender"]), 3)
        self.assertEqual({s["id"]: s for s in result["status"]}["kalender"]["status"], "ok")

    def test_rev_aenderung_hebt_drosselung_auf(self):
        import copy
        self.run_collect()
        cfg = copy.deepcopy(CONFIG)
        for src in cfg["sources"]:
            if src["id"] == "kalender":
                src["rev"] = "2"
        self.fetched.clear()
        collect.run(cfg, self.out, self.state, ctx_factory=self.ctx_factory, geocoder=self.geocoder, now=NOW)
        self.assertTrue([u for u in self.fetched if "land/kalender" in u])  # trotz frischem Stand neu gelesen
        self.fetched.clear()
        collect.run(cfg, self.out, self.state, ctx_factory=self.ctx_factory, geocoder=self.geocoder, now=NOW)
        self.assertFalse([u for u in self.fetched if "land/kalender" in u])  # danach wieder gedrosselt

    def test_deaktivierte_quelle_zeigt_aus_auch_wenn_frisch(self):
        import copy
        self.run_collect()
        cfg = copy.deepcopy(CONFIG)
        for src in cfg["sources"]:
            if src["id"] == "kalender":
                src["enabled"] = False
        result = collect.run(cfg, self.out, self.state, ctx_factory=self.ctx_factory, geocoder=self.geocoder, now=NOW)
        self.assertEqual({s["id"]: s for s in result["status"]}["kalender"]["status"], "deaktiviert")

    def test_bestand_ohne_termine_wird_nachgeruestet(self):
        self.run_collect()
        path = os.path.join(self.out, "meldungen.json")
        data = collect.load_json(path, {})
        for m in data["meldungen"]:
            if m["quelle"] == "dorfzeitung":
                m.pop("termine", None)
                m["text"] = "Konzert am 17. Januar 2027 in der Kirche."
                m["datum"] = "2026-12-20"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.run_collect()
        data = collect.load_json(path, {})
        dz = [m for m in data["meldungen"] if m["quelle"] == "dorfzeitung"]
        self.assertTrue(dz and all(m.get("termine") == ["2027-01-17"] for m in dz))

    def test_bestand_ohne_ortsteil_bleibt_frohnau(self):
        self.run_collect()
        path = os.path.join(self.out, "meldungen.json")
        data = collect.load_json(path, {})
        for m in data["meldungen"]:
            m.pop("orte")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.run_collect()
        self.assertTrue(all(m["orte"] == ["frohnau"] for m in collect.load_json(path, {})["meldungen"]))

    def test_alte_fehlverortung_wird_korrigiert(self):
        self.run_collect()
        path = os.path.join(self.out, "meldungen.json")
        data = collect.load_json(path, {})
        for m in data["meldungen"]:
            if "S1" in m["titel"]:
                m.update({"ort": "Läufer", "lat": 52.63, "lng": 13.29, "genauigkeit": "adresse"})
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        self.run_collect()
        m = [x for x in collect.load_json(path, {})["meldungen"] if "S1" in x["titel"]][0]
        self.assertEqual((m["ort"], m["lat"], m["genauigkeit"]), ("Frohnau", None, "ortsteil"))

    def test_second_run_is_idempotent_and_skips_known_articles(self):
        self.run_collect()
        first = collect.load_json(os.path.join(self.out, "meldungen.json"), {})
        self.fetched.clear()
        self.run_collect()
        second = collect.load_json(os.path.join(self.out, "meldungen.json"), {})
        self.assertEqual(first["anzahl"], second["anzahl"])
        # Einzelmeldungen der Polizei werden nicht erneut geladen
        self.assertFalse([u for u in self.fetched if "pressemitteilung.900000" in u])

    def test_failed_viz_keeps_old_items(self):
        self.run_collect()
        old_factory = self.ctx_factory

        def failing(cfg, seen):
            ctx = old_factory(cfg, seen)
            ctx.http_json = lambda url: (_ for _ in ()).throw(sources.netutil.FetchError("HTTP 500"))
            return ctx

        self.ctx_factory = failing
        self.run_collect()
        data = collect.load_json(os.path.join(self.out, "meldungen.json"), {})
        self.assertEqual(len([m for m in data["meldungen"] if m["quelle"] == "viz"]), 1)


if __name__ == "__main__":
    unittest.main()
