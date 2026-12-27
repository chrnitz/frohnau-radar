"""Kleine HTTP-Helfer (nur Standardbibliothek)."""
import json
import time
import urllib.error
import urllib.request

DEFAULT_TIMEOUT = 20


class FetchError(Exception):
    pass


def _decode(data, headers):
    charset = None
    try:
        charset = headers.get_content_charset()
    except Exception:
        pass
    for enc in (charset, "utf-8", "latin-1"):
        if not enc:
            continue
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def get_text(url, user_agent, timeout=DEFAULT_TIMEOUT, retries=2, accept="*/*"):
    """Lädt eine URL und gibt den Text zurück. Wirft FetchError bei Fehlern."""
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": user_agent,
                "Accept": accept,
                "Accept-Encoding": "identity",
                "Accept-Language": "de-DE,de;q=0.9",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read(8 * 1024 * 1024)
                return _decode(data, resp.headers)
        except urllib.error.HTTPError as exc:
            last = "HTTP %s" % exc.code
            if exc.code in (400, 401, 403, 404, 410):
                break  # Wiederholen bringt nichts
        except Exception as exc:  # Timeout, DNS, TLS ...
            last = "%s: %s" % (type(exc).__name__, exc)
        time.sleep(1.5 * (attempt + 1))
    raise FetchError("%s (%s)" % (last, url))


def get_json(url, user_agent, **kwargs):
    text = get_text(url, user_agent, accept="application/json", **kwargs)
    try:
        return json.loads(text)
    except ValueError as exc:
        raise FetchError("Antwort ist kein gültiges JSON (%s): %s" % (url, exc))
