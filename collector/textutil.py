"""Textwerkzeuge: HTML -> Text, Straßen finden, Kategorie bestimmen, Frohnau-Bezug."""
import re
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

BLOCK_TAGS = {
    "p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
    "tr", "section", "article", "header", "footer", "table", "blockquote",
    "hr", "main", "nav", "aside", "figure", "figcaption", "dd", "dt",
}
SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "title"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self._skip += 1
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(src):
    """HTML -> Text, Zeilenumbrüche bei Blockelementen, leere Zeilen entfernt."""
    parser = _TextExtractor()
    parser.feed(src or "")
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    # Manche Seiten enthalten Windows-Zeichen (z. B. Anführungszeichen) an unsichtbaren Stellen: umwandeln statt Kästchen zeigen
    text = re.sub(r"[\x80-\x9f]", lambda m: m.group(0).encode("latin-1").decode("cp1252", "ignore"), text)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def snippet(text, limit=300):
    """Kurzer Auszug, möglichst an einer Satzgrenze beendet."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    idx = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if idx > limit * 0.5:
        return cut[: idx + 1]
    return cut.rsplit(" ", 1)[0] + " …"


# ---------------------------------------------------------------- Frohnau-Bezug
_FOLD = str.maketrans({"ß": "ss", "ä": "ae", "ö": "oe", "ü": "ue", "\u00ad": None, "\u200b": None, "\u2011": "-", "–": "-", "—": "-"})


def fold(value):
    """Unscharfe Normalisierung: Groß/Klein, ß/ss, Umlaute/ae-oe-ue, Silbentrennzeichen, Bindestriche, Mehrfach-Leerzeichen."""
    return re.sub(r"\s+", " ", str(value).lower().translate(_FOLD))


def mentions_frohnau(text, keywords=("Frohnau", "13465")):
    folded = fold(text)
    for kw in keywords:
        if kw.isdigit():
            if re.search(r"\b%s\b" % re.escape(kw), text):
                return True
        else:
            needle = fold(kw)
            if needle in folded:
                return True
            # Schreibvarianten wie "Zeltinger Str." / "Zeltinger-Straße" / "Zeltingerstraße"
            loose = needle.replace("-", " ").replace("  ", " ")
            if loose != needle and loose in folded.replace("-", " "):
                return True
    return False


def ort_erwaehnt(text, ort):
    """Nennt der Text diesen Ortsteil? ort: Abschnitt aus config.json (keywords, street_keywords, ignorieren).
    'ignorieren' sind Namen, die den Ort enthalten, aber woanders liegen (z. B. Hermsdorfer Straße in Wittenau)."""
    if ort.get("ignorieren"):
        text = fold(text)
        for name in ort["ignorieren"]:
            text = text.replace(fold(name), " ")
    return mentions_frohnau(text, list(ort["keywords"]) + list(ort.get("street_keywords", [])))


# ---------------------------------------------------------------- Straßen
_SUFFIX = r"(?:stra(?:ß|ss)e|str\.|weg|allee|platz|damm|chaussee|ring|pfad|steig|gasse|ufer|zeile|promenade|korso)"
_CAP = r"[A-ZÄÖÜ][a-zäöüß]{2,}"
# Zusammengesetzt: "Ludolfingerplatz", "Hubertusstraße", "Maximilian-Kolbe-Straße"
_COMPOUND = re.compile(r"\b((?:%s-)*%s%s)(?:\s+(\d{1,3}[a-z]?)\b)?" % (_CAP, _CAP.replace("{2,}", "{1,}"), _SUFFIX))
# Zwei Wörter: "Frohnauer Straße", "Zeltinger Platz"
_TWO_WORDS = re.compile(r"\b(%s)\s+((?:Straße|Strasse|Platz|Weg|Allee|Damm|Chaussee|Ring|Pfad|Steig|Gasse|Ufer)\b|Str\.)(?:\s+(\d{1,3}[a-z]?)\b)?" % _CAP)
# Mit Bindestrich: "Franz-Schubert-Straße", "Max-Beckmann-Platz"
_BINDESTRICH = re.compile(r"(?<![\w-])((?:%s-){1,3}(?:Straße|Strasse|Platz|Weg|Allee|Damm|Ring|Promenade|Str\.))(?:\s+(\d{1,3}[a-z]?)\b)?" % _CAP)

_STOP_FIRST = {
    "Der", "Die", "Das", "Den", "Dem", "Des", "Ein", "Eine", "Einen", "Einem", "Auf", "Vom",
    "Beim", "Dieser", "Diesem", "Diesen", "Diese", "Seinen", "Ihren", "Seine", "Ihre",
    "Zum", "Zur", "Dort", "Hier", "Dann", "Dabei", "Nach", "Über", "Unter", "Neben",
    "Wegen", "Durch", "Statt", "Entlang", "Gegen", "Ohne", "Rund",
}


# Wörter, die wie Straßen enden, aber keine sind
_KEINE_STRASSE = {
    "spielplatz", "sportplatz", "parkplatz", "marktplatz", "arbeitsplatz", "stellplatz", "festplatz", "bolzplatz", "fußballplatz",
    "ausbildungsplatz", "studienplatz", "schulplatz", "kitaplatz", "tennisplatz", "campingplatz", "vorplatz", "sitzplatz", "startplatz",
    "schulweg", "radweg", "gehweg", "fußweg", "heimweg", "umweg", "hinweg", "rückweg", "waldweg", "feldweg", "wanderweg", "beweg", "mauerweg",
    "fahrradstraße", "einbahnstraße", "nebenstraße", "wohnstraße", "spielstraße", "bundesstraße", "landstraße", "sackgasse",
    "bürgersteig", "bahnsteig", "aussteig", "einsteig", "bahndamm", "staudamm", "hering", "mehring", "thüring", "strandpromenade", "uferpromenade",
}


def keine_strasse(name):
    """Ist das Wort nur scheinbar ein Straßenname? 'Läufer' und 'Käufer' enden zufällig auf '-ufer'."""
    wort = re.sub(r"\s+\d+[a-z]?$", "", name or "").strip().lower()
    return wort in _KEINE_STRASSE or (" " not in wort and "-" not in wort and wort.endswith("ufer"))


def _normalize_street(name):
    name = re.sub(r"(\s+|-)Str\.$", lambda m: m.group(1) + "Straße", name)
    name = re.sub(r"str\.$", "straße", name)
    name = name.replace("Strasse", "Straße").replace("strasse", "straße")
    return name


def find_streets(text, limit=3):
    """Gibt [(Straße, Hausnummer|None)] in Reihenfolge des Auftretens zurück."""
    found = []
    seen = set()
    candidates = []
    for m in _COMPOUND.finditer(text or ""):
        candidates.append((m.start(), m.group(1), m.group(2)))
    for m in _BINDESTRICH.finditer(text or ""):
        candidates.append((m.start(), m.group(1), m.group(2)))
    for m in _TWO_WORDS.finditer(text or ""):
        first, second = m.group(1), m.group(2)
        if first in _STOP_FIRST:
            continue
        candidates.append((m.start(), "%s %s" % (first, second), m.group(3)))
    for _, name, number in sorted(candidates, key=lambda c: c[0]):
        name = _normalize_street(name)
        key = name.lower()
        if key in seen or keine_strasse(name):
            continue
        seen.add(key)
        found.append((name, number))
        if len(found) >= limit:
            break
    return found


LANDMARKS = [
    "S-Bahnhof Frohnau", "Bahnhof Frohnau", "Kasinoturm", "Centre Bagatelle",
    "Invalidensiedlung", "Stadtteilbibliothek Frohnau",
]


def find_landmarks(text):
    return [name for name in LANDMARKS if re.search(re.escape(name), text or "", re.IGNORECASE)]


# ---------------------------------------------------------------- Kategorie
CAT_KEYWORDS = [
    ("feuerwehr", [r"feuerwehr", r"\bbrand\b", r"brannte", r"löscharbeiten", r"rettungsdienst", r"rettungswagen", r"\bbrände\b"]),
    ("polizei", [r"polizei", r"festnahme", r"einbruch", r"tatverdächtig", r"diebstahl"]),
    # "Bahnhof" allein zählt nicht: S-Bahnhof Frohnau kommt oft nur als Ortsangabe vor.
    ("verkehr", [r"s-bahn(?!hof)", r"\bs1\b", r"\bs8\b", r"\bs85\b", r"sperrung", r"\bgesperrt", r"baustelle", r"verkehr", r"ersatzverkehr", r"fahrbahn", r"umleitung", r"\bbvg\b", r"\bbuslinie", r"\bbusse?\b", r"zugausfall", r"zugverkehr"]),
    ("wohnen", [r"neubau", r"bebauungsplan", r"wohnungsbau", r"wohnungen", r"bauprojekt", r"bauvorhaben", r"grundstück", r"baugenehmigung", r"quartier", r"nachverdichtung"]),
    ("politik", [r"\bbvv\b", r"bezirksverordnet", r"bürgermeister", r"\bcdu\b", r"\bspd\b", r"\bgrüne", r"\bafd\b", r"\blinke\b", r"\bfdp\b", r"\bwahl", r"\bantrag", r"stadtrat", r"stadträtin", r"abgeordnet"]),
    ("verwaltung", [r"bezirksamt", r"\bamt\b", r"behörde", r"genehmigung", r"bürgeramt", r"verwaltung"]),
    ("oeffentlich", [r"konzert", r"theater", r"lesung", r"ausstellung", r"festival", r"\bfest\b", r"kabarett", r"\bchor\b", r"gottesdienst", r"kirche", r"gemeinde", r"flohmarkt", r"weihnachtsmarkt", r"\bmarkt\b", r"kultur", r"bühne", r"veranstaltung", r"\bverein", r"\bschule", r"\bkita\b", r"\bsport", r"gastgeber", r"publikum", r"begeistert", r"museum", r"bibliothek", r"\bpark\b", r"spielplatz", r"jubiläum"]),
]

TITLE_WEIGHT = 3


def classify(text, fallback="oeffentlich", force=None, title=""):
    """Ordnet eine Kategorie zu. 'force' setzt sie fest (z. B. Polizei-Quelle).

    Treffer im Titel zählen dreifach, weil der Titel das Thema nennt, der Text
    dagegen oft nur Orte (z. B. "am S-Bahnhof")."""
    if force:
        return force
    low = (text or "").lower()
    low_title = (title or "").lower()
    best, best_score = None, 0
    for cat, patterns in CAT_KEYWORDS:
        score = sum(len(re.findall(p, low)) + TITLE_WEIGHT * len(re.findall(p, low_title)) for p in patterns)
        if score > best_score:
            best, best_score = cat, score
    return best or fallback


# ------------------------------------------------------------------ Bauzeiten
_ZAHLWORT = {"ein": 1, "eine": 1, "einen": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7,
             "acht": 8, "neun": 9, "zehn": 10, "elf": 11, "zwölf": 12}
_QUARTAL = {"ersten": 1, "zweiten": 2, "dritten": 3, "vierten": 4}
_JAHRESZEIT = {"frühjahr": 5, "frühling": 5, "sommer": 8, "herbst": 11}
_BAU_RE = re.compile(r"bau|sperr|arbeiten|fahrbahn|erneuer|sanier|instandsetz|umleitung", re.IGNORECASE)
_ZEITPUNKT_RE = re.compile(
    r"(?:(?P<tag>\d{1,2})\.\s*(?:(?P<tmon>%(m)s)\b\.?|(?P<tnum>\d{1,2})\.)\s*(?P<tjahr>20\d\d)?"
    r"|(?:(?P<teil>anfang|mitte|ende)\s+(?:des\s+)?)?(?:(?P<q>[1-4]|ersten|zweiten|dritten|vierten)\.?\s*quartals?|(?P<mon>%(m)s)\b|(?P<zeit>frühjahr|frühling|sommer|herbst))\s+(?P<jahr>20\d\d)"
    r"|(?:(?P<teil2>anfang|mitte|ende)\s+)?(?P<nurjahr>20\d\d))(?!\d)" % {"m": "januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember"},
    re.IGNORECASE)
_BIS_WANN_RE = re.compile(r"\bbis\s+(?:(?:voraussichtlich|etwa|ca\.|circa|zum|zur|in\s+den|einschließlich|spätestens)\s+)*$", re.IGNORECASE)
_DAUER_RE = re.compile(r"\b(?:dauer\w*|für)\s+(?:\w+\s+){0,2}?(?P<n>\d{1,2}|%s)\s+(?P<e>Wochen?|Monate?n?)\b" % "|".join(_ZAHLWORT), re.IGNORECASE)


def _monatsende(year, month):
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def _zeitpunkt(m, ref=None, beginn=False):
    """Treffer von _ZEITPUNKT_RE -> Datum. Ungenaue Angaben: letzter Tag des Zeitraums, mit beginn=True der erste."""
    try:
        if m.group("tag"):
            month = _MONATE[m.group("tmon").lower()] if m.group("tmon") else int(m.group("tnum"))
            return _mk_date(int(m.group("tag")), month, int(m.group("tjahr")) if m.group("tjahr") else None, ref or date.today())
        teil = (m.group("teil") or m.group("teil2") or "").lower()
        if m.group("nurjahr"):
            year, first, last = int(m.group("nurjahr")), 1, 12
        else:
            year = int(m.group("jahr"))
            if m.group("q"):
                q = _QUARTAL.get(m.group("q").lower()) or int(m.group("q"))
                first, last = 3 * q - 2, 3 * q
            elif m.group("mon"):
                first = last = _MONATE[m.group("mon").lower()]
            else:
                last = _JAHRESZEIT[m.group("zeit").lower()]
                first = last - 2
        if beginn:
            return date(year, first, 1)
        spanne = last - first
        if teil == "anfang":
            last = first + spanne // 3
        elif teil == "mitte":
            last = first + spanne // 2 + (1 if spanne > 6 else 0)
        return _monatsende(year, last)
    except (ValueError, KeyError):
        return None


def parse_zeitpunkt(text, beginn=False):
    """'4.Quartal 2025' / 'Ende 2026' / '25. August 2026' -> Datum oder None"""
    m = _ZEITPUNKT_RE.search(text or "")
    return _zeitpunkt(m, beginn=beginn) if m else None


def find_bauende(title, text, ref):
    """Sucht im Artikel, bis wann gebaut oder gesperrt wird. -> ISO-Datum oder None.

    Zählt nur in Sätzen, die vom Bauen handeln. 'dauert etwa acht Wochen' wird ab dem ersten
    genannten Termin gerechnet, sonst ab der Veröffentlichung."""
    try:
        ref_d = datetime.strptime(str(ref)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    if re.search(r"abgeschlossen|wieder frei|beendet|fertiggestellt", title or "", re.IGNORECASE):
        return None
    ganz = "%s.\n%s" % (title or "", text or "")
    enden = []
    # Satzende nur vor Großbuchstaben nach einem Wort, damit '26. Oktober' und '4. Quartal' ganz bleiben
    for satz in re.split(r"(?<=[a-zäöüß)“\"][.!?])\s+(?=[A-ZÄÖÜ„])|(?<=\d{4}\.)\s+(?=[A-ZÄÖÜ„])|\n", ganz):
        if not _BAU_RE.search(satz):
            continue
        for m in _ZEITPUNKT_RE.finditer(satz):
            if _BIS_WANN_RE.search(satz[:m.start()]):
                enden.append(_zeitpunkt(m, ref_d))
        m = _DAUER_RE.search(satz)
        if m and not re.search(r"\b(?:haben|hatten|hat)\b.*gedauert", satz):
            n = _ZAHLWORT.get(m.group("n").lower()) or int(m.group("n"))
            start = (find_event_dates(ganz, ref_d) or [ref_d.isoformat()])[0]
            tage = n * 7 if m.group("e").lower().startswith("w") else n * 30
            enden.append(datetime.strptime(start, "%Y-%m-%d").date() + timedelta(days=tage))
    enden = [d for d in enden if d and ref_d <= d <= ref_d + timedelta(days=6 * 366)]
    return max(enden).isoformat() if enden else None


# ------------------------------------------------------------------ Termine im Text
_MONATE = {
    "januar": 1, "jan": 1, "februar": 2, "feb": 2, "märz": 3, "maerz": 3, "mär": 3, "mrz": 3,
    "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7, "august": 8, "aug": 8,
    "september": 9, "sept": 9, "sep": 9, "oktober": 10, "okt": 10, "november": 11, "nov": 11,
    "dezember": 12, "dez": 12,
}
_MON_RE = "|".join(sorted(_MONATE, key=len, reverse=True))
# Kopfzeilen mit dem Veröffentlichungsdatum sind kein Termin
_KOPF_RE = re.compile(
    r"(?:Pressemitteilung|Polizeimeldung|Meldung|Nr\.\s*\d+)(?:\s+Nr\.\s*\d+)?\s+vom\s+\d{1,2}\.\d{1,2}\.\d{2,4}"
    r"|(?:Stand|Veröffentlicht(?: am)?|Aktualisiert(?: am)?)\s*:?\s*\d{1,2}\.\d{1,2}\.\d{2,4}",
    re.IGNORECASE)
_NUM_RE = re.compile(r"(?<![\d.,])(\d{1,2})\.(\d{1,2})\.(?:(\d{4})(?!\d)|(\d{2})(?![\d.]))?")
_TXT_RE = re.compile(
    r"(?<![\d.])(\d{1,2})\.?\s*(?:(?:und|bis|&|[-–/])\s*(\d{1,2})\.\s*)?(%s)\b\.?(?:\s+(\d{4})(?!\d))?" % _MON_RE,
    re.IGNORECASE)
_BIS_RE = re.compile(r"\bbis\s+(?:zum\s+|einschl(?:ießlich|\.)\s+|spätestens\s+)?$", re.IGNORECASE)
MAX_TERMINE = 6


def _mk_date(day, month, year, ref):
    """Datum bauen. Ohne Jahr: das nächste Vorkommen ab etwa 30 Tage vor dem Bezugsdatum."""
    try:
        if year is None:
            d = date(ref.year, month, day)
            if d < ref - timedelta(days=30):
                d = date(ref.year + 1, month, day)
            return d
        if year < 100:
            year += 2000
        return date(year, month, day)
    except ValueError:
        return None


def find_event_dates(text, ref, horizon_days=400):
    """Findet Termine im Text und liefert sortierte ISO-Daten ('JJJJ-MM-TT').

    ref: Veröffentlichungsdatum (date oder ISO-Text). Berücksichtigt werden nur Daten ab ref
    (vergangene Hinweise wie 'am 8. Mai 1945' fallen weg). Datumsangaben, vor denen 'bis' steht,
    zählen nur, wenn der Text auch einen Beginn nennt ('ab 5.1. bis 31.3.')."""
    if isinstance(ref, str):
        try:
            ref = datetime.strptime(ref[:10], "%Y-%m-%d").date()
        except ValueError:
            return []
    if not text:
        return []
    text = _KOPF_RE.sub(" ", text)
    found = []  # (date, nach_bis)
    spans = []

    def add(d, pos, plain, nach_bis=None):
        if d is None or d < ref or d > ref + timedelta(days=horizon_days):
            return
        if nach_bis is None:
            nach_bis = bool(_BIS_RE.search(plain[max(0, pos - 30):pos]))
        found.append((d, nach_bis))

    for m in _TXT_RE.finditer(text):
        month = _MONATE[m.group(3).lower()]
        year = int(m.group(4)) if m.group(4) else None
        days = [int(m.group(1))] + ([int(m.group(2))] if m.group(2) else [])
        for i, day in enumerate(days):
            add(_mk_date(day, month, year, ref), m.start(), text, None if i == 0 else False)
        spans.append((m.start(), m.end()))
    for m in _NUM_RE.finditer(text):
        if any(a <= m.start() < b for a, b in spans):
            continue
        year = int(m.group(3)) if m.group(3) else (int(m.group(4)) if m.group(4) else None)
        add(_mk_date(int(m.group(1)), int(m.group(2)), year, ref), m.start(), text)
    if not found:
        return []
    if any(not nach_bis for _, nach_bis in found):
        keep = {d for d, _ in found}
    else:
        keep = set()
    return [d.isoformat() for d in sorted(keep)][:MAX_TERMINE]
