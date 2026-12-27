"""Geocoding über Nominatim (OpenStreetMap) mit Cache und Frohnau-Begrenzung."""
import json
import os
import time
import urllib.parse

import netutil

NOMINATIM = "https://nominatim.openstreetmap.org/search"
MISS_TTL_DAYS = 30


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
    def _inside(self, lat, lng):
        b = self.bbox
        return b["south"] <= lat <= b["north"] and b["west"] <= lng <= b["east"]

    def _url(self, query):
        b = self.bbox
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
    def lookup(self, query):
        """Liefert {'lat','lng'} oder None. Ergebnisse außerhalb von Frohnau zählen nicht."""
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
            data = self._fetch_json(self._url(query))
        except netutil.FetchError:
            return None  # nicht cachen, nächster Lauf versucht es erneut
        self.dirty = True
        if isinstance(data, list) and data:
            try:
                lat, lng = float(data[0]["lat"]), float(data[0]["lon"])
            except (KeyError, ValueError, TypeError):
                lat = lng = None
            if lat is not None and self._inside(lat, lng):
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
