"""Textwerkzeuge: HTML -> Text, Straßen finden, Kategorie bestimmen, Frohnau-Bezug."""
import re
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


# ---------------------------------------------------------------- Straßen
_SUFFIX = r"(?:stra(?:ß|ss)e|str\.|weg|allee|platz|damm|chaussee|ring|pfad|steig|gasse|ufer|zeile|promenade)"
_CAP = r"[A-ZÄÖÜ][a-zäöüß]{2,}"
# Zusammengesetzt: "Ludolfingerplatz", "Hubertusstraße", "Maximilian-Kolbe-Straße"
_COMPOUND = re.compile(r"\b((?:%s-)*%s%s)(?:\s+(\d{1,3}[a-z]?)\b)?" % (_CAP, _CAP.replace("{2,}", "{1,}"), _SUFFIX))
# Zwei Wörter: "Frohnauer Straße", "Zeltinger Platz"
_TWO_WORDS = re.compile(r"\b(%s)\s+(Straße|Strasse|Platz|Weg|Allee|Damm|Chaussee|Ring|Pfad|Steig|Gasse|Ufer)\b(?:\s+(\d{1,3}[a-z]?)\b)?" % _CAP)

_STOP_FIRST = {
    "Der", "Die", "Das", "Den", "Dem", "Des", "Ein", "Eine", "Einen", "Einem", "Auf", "Vom",
    "Beim", "Dieser", "Diesem", "Diesen", "Diese", "Seinen", "Ihren", "Seine", "Ihre",
    "Zum", "Zur", "Dort", "Hier", "Dann", "Dabei", "Nach", "Über", "Unter", "Neben",
    "Wegen", "Durch", "Statt", "Entlang", "Gegen", "Ohne", "Rund",
}


def _normalize_street(name):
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
    for m in _TWO_WORDS.finditer(text or ""):
        first, second = m.group(1), m.group(2)
        if first in _STOP_FIRST:
            continue
        candidates.append((m.start(), "%s %s" % (first, second), m.group(3)))
    for _, name, number in sorted(candidates, key=lambda c: c[0]):
        name = _normalize_street(name)
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        found.append((name, number))
        if len(found) >= limit:
            break
    return found


LANDMARKS = [
    "S-Bahnhof Frohnau", "Bahnhof Frohnau", "Kasinoturm", "Centre Bagatelle",
    "Invalidensiedlung",
]


def find_landmarks(text):
    return [name for name in LANDMARKS if re.search(re.escape(name), text or "", re.IGNORECASE)]


# ---------------------------------------------------------------- Kategorie
CAT_KEYWORDS = [
    ("feuerwehr", [r"feuerwehr", r"\bbrand\b", r"brannte", r"löscharbeiten", r"rettungsdienst", r"rettungswagen", r"\bbrände\b"]),
    ("polizei", [r"polizei", r"festnahme", r"einbruch", r"tatverdächtig", r"diebstahl"]),
    # "Bahnhof" allein zählt nicht: S-Bahnhof Frohnau kommt oft nur als Ortsangabe vor.
    ("verkehr", [r"s-bahn(?!hof)", r"\bs1\b", r"\bs8\b", r"\bs85\b", r"sperrung", r"baustelle", r"verkehr", r"ersatzverkehr", r"fahrbahn", r"umleitung", r"\bbvg\b", r"\bbuslinie", r"\bbusse?\b", r"zugausfall", r"zugverkehr"]),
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
