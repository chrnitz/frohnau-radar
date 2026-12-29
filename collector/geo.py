"""Geocoding über Nominatim (OpenStreetMap) mit Cache und Begrenzung auf den Ortsteil."""
import json
import math
import os
import time
import urllib.parse

import netutil

NOMINATIM = "https://nominatim.openstreetmap.org/search"
MISS_TTL_DAYS = 30
GRENZ_PUFFER_M = 300  # Punkte so nah an der Ortsgrenze zählen für beide Ortsteile


def _abstand_m(lat, lng, grenze):
    """0, wenn der Punkt im Vieleck liegt, sonst Abstand zum Rand in Metern. grenze: [[lat, lng], ...]"""
    kx = 111320 * math.cos(math.radians(lat))
    pts = [((p[1] - lng) * kx, (p[0] - lat) * 110570) for p in grenze]
    drin, best = False, float("inf")
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        if (y1 > 0) != (y2 > 0) and 0 < (x2 - x1) * (0 - y1) / (y2 - y1) + x1:
            drin = not drin
        dx, dy = x2 - x1, y2 - y1
        laenge2 = dx * dx + dy * dy
        t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / laenge2)) if laenge2 else 0.0
        best = min(best, math.hypot(x1 + t * dx, y1 + t * dy))
    return 0.0 if drin else best


def in_bbox(lat, lng, b):
    return b["south"] <= lat <= b["north"] and b["west"] <= lng <= b["east"]


def orte_am_punkt(lat, lng, config, orte):
    """Zu welchen Ortsteilen gehört ein Punkt? Nahe der Grenze zu beiden, weit außerhalb zu keinem."""
    treffer = [o for o in orte if _abstand_m(lat, lng, config[o]["grenze"]) <= GRENZ_PUFFER_M]
    # Randlagen (z. B. B96 in Glienicke) zählen, wo so eingestellt, weiter über den rechteckigen Suchbereich
    return treffer or [o for o in orte if config[o].get("bbox_reicht") and in_bbox(lat, lng, config[o]["bbox"])]


class Geocoder:
    def __init__(self, cache_path, user_agent, bbox, max_calls=20, delay=1.1, fetch_json=None, enabled=True):
        self.cache_path = cache_path
        self.user_agent = user_agent
        self.bbox = bbox
        self.max_calls = max_calls
        self.delay = delay
        self.enabled = enabled
        self._fetch_json = fetch_json or (lambda url: netutil.get_json(url, user_agent, retries=1))
        self.calls = 0
        self._last_call = 0.0
        self.cache = {}
        self.dirty = False
        if os.path.exists(cache_path):
            try:
                with open(cache_path, encoding="utf-8") as fh:
                    self.cache = json.load(fh)
            except (OSError, ValueError):
                self.cache = {}

    # ------------------------------------------------------------------ intern
    def _url(self, query, b):
        params = {
            "q": query,
            "format": "jsonv2",
            "limit": 1,
            "accept-language": "de",
            # viewbox: links, oben, rechts, unten
            "viewbox": "%s,%s,%s,%s" % (b["west"], b["north"], b["east"], b["south"]),
            "bounded": 1,
        }
        return NOMINATIM + "?" + urllib.parse.urlencode(params)

    # ------------------------------------------------------------------ öffentlich
    def lookup(self, query, bbox=None):
        """Liefert {'lat','lng'} oder None. Ergebnisse außerhalb des Suchbereichs (Standard: Frohnau) zählen nicht."""
        bbox = bbox or self.bbox
        key = " ".join(query.lower().split())
        now = time.time()
        hit = self.cache.get(key)
        if hit:
            if not hit.get("miss"):
                return {"lat": hit["lat"], "lng": hit["lng"]}
            if now - hit.get("t", 0) < MISS_TTL_DAYS * 86400:
                return None
        if not self.enabled or self.calls >= self.max_calls:
            return None
        wait = self.delay - (now - self._last_call)
        if wait > 0 and self._last_call:
            time.sleep(wait)
        self.calls += 1
        self._last_call = time.time()
        try:
            data = self._fetch_json(self._url(query, bbox))
        except netutil.FetchError:
            return None  # nicht cachen, nächster Lauf versucht es erneut
        self.dirty = True
        if isinstance(data, list) and data:
            try:
                lat, lng = float(data[0]["lat"]), float(data[0]["lon"])
            except (KeyError, ValueError, TypeError):
                lat = lng = None
            if lat is not None and in_bbox(lat, lng, bbox):
                self.cache[key] = {"lat": round(lat, 6), "lng": round(lng, 6), "t": int(now)}
                return {"lat": round(lat, 6), "lng": round(lng, 6)}
        self.cache[key] = {"miss": True, "t": int(now)}
        return None

    def save(self):
        if not self.dirty:
            return
        os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
        with open(self.cache_path, "w", encoding="utf-8") as fh:
            json.dump(self.cache, fh, ensure_ascii=False, indent=0, sort_keys=True)
        self.dirty = False
