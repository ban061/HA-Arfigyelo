#!/usr/bin/env python3
"""
Hardverapró figyelő – a hirdetéseket a piaci árhoz méri, és csak a tényleg jó dealekről értesít.

Működés:
  1. Letölti a megadott keresőoldalakat (több oldalon át).
  2. A címből felismeri a modellt (pl. "iPhone 15 Pro 256GB"), és kiszűri a törött/zárolt/letiltható stb. hirdetéseket.
  3. Modellenként piaci mediánt számol (az utóbbi napok összes hirdetéséből, a state.json-ban gyűjtve).
  4. Ami a medián alatt van legalább X%-kal, azt "jelölt"-nek veszi, megnyitja a hirdetést,
     ellenőrzi az eladó értékelését, az átvételi módokat és a leírást, és értesít.

Használat:
  python hardverapro_watcher.py --diagnose   # próba: mit lát az oldalon, nem értesít, nem ment
  python hardverapro_watcher.py --once       # egy futás (GitHub Actions ezt hívja)
  python hardverapro_watcher.py --loop       # folyamatos futás saját gépen
  python hardverapro_watcher.py --once --dry-run   # mint a --once, de nem ment és nem küld értesítést
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import re
import statistics
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests
import yaml
from bs4 import BeautifulSoup

log = logging.getLogger("hwa")
UTC = timezone.utc
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "hu-HU,hu;q=0.9,en;q=0.5",
}
PRICE_RE = re.compile(r"\d[\d\s\u00a0.]*\s*Ft", re.I)


# ------------------------------------------------------------------ segédek --

def norm(text: str) -> str:
    """Kisbetű, ékezetek nélkül."""
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def parse_price(text: str | None) -> int | None:
    if not text:
        return None
    m = re.search(r"\d[\d\s\u00a0.]*", text)
    digits = re.sub(r"\D", "", m.group(0)) if m else ""
    return int(digits) if digits else None


def fmt(price: float | int | None) -> str:
    return f"{int(price):,}".replace(",", " ") + " Ft" if price is not None else "?"


def now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Ad:
    ad_id: str
    title: str
    price: int | None
    url: str
    seller: str | None = None
    key: str | None = None


# --------------------------------------------------- modellfelismerés (cím) --

STORAGES = {16, 32, 64, 128, 256, 512, 1024, 2048}


def find_storage(t: str, allowed=STORAGES) -> int | None:
    for m in re.finditer(r"(?<![\d.,])(\d{1,4})\s?(gb|g|tb|t)\b", t):
        n = int(m.group(1)) * (1024 if m.group(2) in ("tb", "t") else 1)
        if n in allowed:
            return n
    return None


def sto(n: int) -> str:
    return f"{n // 1024}TB" if n >= 1024 else f"{n}GB"


def key_iphone(t: str) -> str | None:
    m = re.search(r"\biphone\s*-?\s*(?P<gen>air|se|xr|xs|x|\d{1,2})(?P<e>e)?(?!\d)(?P<rest>.*)", t)
    if not m:
        return None
    gen, rest = m.group("gen"), m.group("rest").lstrip(" -+,(/")
    storage = find_storage(t)
    if not storage:
        return None
    if gen == "se":
        if re.search(r"2022|\b3\b|3\.?\s*gen|3rd", rest[:25]):
            name = "iPhone SE 2022"
        elif re.search(r"2020|\b2\b|2\.?\s*gen|2nd", rest[:25]):
            name = "iPhone SE 2020"
        else:
            return None
        return f"{name} {sto(storage)}"
    v = re.match(r"(pro\s*max|promax|pro|plus|mini|max)\b", rest)
    variant = ""
    if v:
        variant = " " + re.sub(r"\s+", " ", v.group(1).replace("promax", "pro max")).title()
    base = {"air": "Air", "xr": "XR", "xs": "XS", "x": "X"}.get(gen, gen)
    return f"iPhone {base}{'e' if m.group('e') else ''}{variant} {sto(storage)}"


def key_ipad(t: str) -> str | None:
    m = re.search(r"\bipad\b(?P<rest>.*)", t)
    if not m:
        return None
    rest = m.group("rest")
    storage = find_storage(t)
    if not storage:
        return None
    fam_m = re.search(r"\b(pro|air|mini)\b", rest[:25])
    fam = fam_m.group(1) if fam_m else ""
    after = rest[fam_m.end():] if fam_m else rest
    chip = re.search(r"\bm([1-4])\b", t)
    year = re.search(r"\b(20(?:1[5-9]|2[0-6]))\b", t)
    size_m = re.search(r"\b(9[.,]7|10[.,][259]|8[.,]3|11|12[.,]9|13)\s*(?:\"|''|”|inch|col|colos|coll)", t)
    size = size_m.group(1).replace(",", ".") if size_m else None
    gen = None
    num = re.match(r"[\s\-]*(\d{1,2}(?:[.,]\d)?)\b(?!\s*(?:gb|tb|g\b))", after)
    if num:
        n = num.group(1).replace(",", ".")
        if "." in n or (n in ("11", "13") and fam in ("pro", "air")):
            size = size or n
        elif int(float(n)) <= 13:
            gen = n
    g2 = re.search(r"\b(\d{1,2})\.?\s*(?:gen|generacio)", t)
    gen = gen or (g2.group(1) if g2 else None)
    ident = chip.group(0).upper() if chip else (f"gen{gen}" if gen else (year.group(1) if year else None))
    if not ident:
        return None
    cell = "Cellular" if re.search(r"\b(cellular|lte|5g|4g|sim|esim)\b", t) else "WiFi"
    parts = ["iPad", fam.title(), size or "", ident, sto(storage), cell]
    return " ".join(p for p in parts if p)


def key_watch(t: str) -> str | None:
    m = re.search(r"\bapple\s*watch\b(?P<rest>.*)", t) or re.search(r"\biwatch\b(?P<rest>.*)", t)
    if not m:
        return None
    rest = m.group("rest")
    size = re.search(r"\b(38|40|41|42|44|45|46|49)\s*mm", t)
    if not size:
        return None
    f = re.match(r"\W*(?:series\s*(\d{1,2})|s\s*(\d{1,2})\b|ultra\s*(\d)?|se\s*(\d)?|(\d{1,2})\b)", rest[:25])
    if not f:
        return None
    if f.group(1) or f.group(2) or f.group(5):
        fam = f"S{f.group(1) or f.group(2) or f.group(5)}"
    elif "ultra" in f.group(0):
        fam = f"Ultra {f.group(3) or 1}"
    else:
        if not f.group(4):
            return None
        fam = f"SE {f.group(4)}"
    cell = "Cellular" if re.search(r"cellular|\blte\b|esim|gps\s*\+\s*cell", t) else "GPS"
    return f"Apple Watch {fam} {size.group(1)}mm {cell}"


def key_ps5(t: str) -> str | None:
    if not re.search(r"\b(?:ps|playstation)\s*5\b", t):
        return None
    pro = re.search(r"\bpro\b", t)
    slim = re.search(r"\bslim\b", t)
    digital = re.search(r"digital", t)
    disc = re.search(r"\bdisc\b|lemezes|lemezolvas|blu-?ray", t)
    if pro:
        return "PS5 Pro"
    if slim:
        if digital:
            return "PS5 Slim Digital"
        return "PS5 Slim Disc" if disc else None
    if re.search(r"\b825\s?gb\b|\bfat\b", t):
        return "PS5 Fat Digital" if digital else ("PS5 Fat Disc" if disc else None)
    return None


def key_gpu(t: str) -> str | None:
    if re.search(r"\b(pc|gep|konfig|laptop|notebook|szamitogep|asztali|komplett|szett)\b", t):
        return None
    m = re.search(r"\b(rtx|gtx|rx|arc)\s*-?\s*(\d{3,4})\s*(ti\s*super|super|ti|xtx|xt|gre)?(?![a-z0-9])", t)
    if not m:
        return None
    suffix = re.sub(r"\s+", " ", m.group(3)).title() if m.group(3) else ""
    suffix = suffix.replace("Xtx", "XTX").replace("Xt", "XT").replace("Gre", "GRE")
    name = f"{m.group(1).upper()} {m.group(2)}" + (" " + suffix if suffix else "")
    vram = None
    for g in re.finditer(r"(?<![\d.,])(\d{1,2})\s?gb\b", t):
        if 2 <= int(g.group(1)) <= 32:
            vram = int(g.group(1))
            break
    return f"{name} {vram}GB" if vram else name


MODEL_FNS = {"iphone": key_iphone, "ipad": key_ipad, "watch": key_watch, "ps5": key_ps5, "gpu": key_gpu}


# --------------------------------------- kizárandó hirdetések (törött stb.) --

BAD_PATTERNS = [
    r"\btorott", r"\btores", r"\brepedt", r"\brepedes", r"\bserult", r"\bserules",
    r"\bhibas", r"nem\s+mukodik", r"nem\s+toltodik", r"nem\s+kapcsol", r"nem\s+indul",
    r"alkatresz", r"\bbontas", r"vizkar", r"vizsert", r"foltos\s+kijelzo", r"\bbeegett",
    r"icloud(?!\s*(?:mentes|free|tiszta|clean|rendben|ok\b|nelkul))", r"activation\s*lock",
    r"\bzarolt", r"\blezart", r"\blocked\b", r"\bmdm\b", r"\bsim\s*lock",
    r"\bletiltott", r"\bletilthat", r"\bblokkolt", r"\bblokkolhat", r"\btiltolist",
    r"\bfeketelist", r"\bblacklist", r"\bkartyafugg(?:o|\b)", r"\bszolgaltatofugg(?:o|\b)",
    r"\breszlet", r"kifizetetlen", r"\btorleszt",
    r"felvasarl", r"\bkeresek\b", r"\bkeresem\b", r"\bvasarolnek\b", r"\bbeszamit",
]
NEG_BEFORE = re.compile(r"\b(?:nem|nincs|nelkul|ne)\s+(?:\w+\s+)?$")


def bad_reason(text: str, extra: list[str] | None = None) -> str | None:
    """Visszaadja az első találó kizáró kifejezést (tagadás figyelembevételével), vagy None-t."""
    t = norm(text)
    pats = BAD_PATTERNS + [re.escape(norm(x)) for x in (extra or [])]
    for p in pats:
        for m in re.finditer(p, t):
            if m.group(0).startswith("tores") and t[m.end():m.end() + 6].lstrip().startswith("mentes"):
                continue
            tail = t[m.end():m.end() + 8].lstrip()
            if tail.startswith("mentes") or tail.startswith("nelkul"):
                continue
            if NEG_BEFORE.search(t[max(0, m.start() - 16):m.start()]):
                continue
            return m.group(0)
    return None


# ------------------------------------------------------------- hálózat -------

def http_get(session: requests.Session, url: str, retries: int = 2) -> requests.Response:
    last: Exception | None = None
    for i in range(retries + 1):
        try:
            r = session.get(url, headers=HEADERS, timeout=25)
            if r.status_code in (429, 503) and i < retries:
                time.sleep(6 * (i + 1))
                continue
            return r
        except requests.RequestException as e:
            last = e
            time.sleep(3)
    raise last or RuntimeError("ismeretlen hálózati hiba")


def polite_sleep(settings: dict) -> None:
    time.sleep(random.uniform(*settings.get("delay_seconds", [2.0, 4.0])))


# ------------------------------------------------- listaoldal feldolgozása ----

def find_container(a, pattern: str):
    node = a
    for _ in range(8):
        if PRICE_RE.search(node.get_text(" ", strip=True)):
            break
        parent = node.parent
        if parent is None or parent.name in ("body", "html"):
            break
        links = {x.get("href") for x in parent.find_all("a", href=True) if pattern in x["href"]}
        if len(links) > 1:
            break
        node = parent
    return node


def parse_listing(soup: BeautifulSoup, base: str, settings: dict) -> list[Ad]:
    pattern = settings.get("ad_link_pattern", "/apro/")
    ads: dict[str, Ad] = {}
    for a in soup.find_all("a", href=True):
        if pattern not in a["href"]:
            continue
        url = urljoin(base, a["href"])
        p = urlsplit(url)
        ad_id = urlunsplit((p.scheme, p.netloc, p.path, "", ""))
        box = find_container(a, pattern)
        titles = [x.get_text(" ", strip=True) or x.get("title", "")
                  for x in box.find_all("a", href=True) if x["href"] == a["href"]]
        title = max(titles, key=len, default="")
        if not title:
            continue
        pel = box.select_one('[class*="price"]')
        price = parse_price(pel.get_text(" ", strip=True)) if pel else None
        if price is None:
            m = PRICE_RE.search(box.get_text(" ", strip=True))
            price = parse_price(m.group(0)) if m else None
        seller_a = box.find("a", href=re.compile(r"/hirdeto/|/felhasznalo"))
        seller = seller_a.get_text(" ", strip=True) if seller_a else None
        old = ads.get(ad_id)
        if old is None or len(title) > len(old.title):
            ads[ad_id] = Ad(ad_id, title, price, url, seller)
    return list(ads.values())


def find_next(soup: BeautifulSoup, base: str) -> str | None:
    a = soup.select_one('a[rel="next"], link[rel="next"]')
    if a is not None and a.get("href"):
        return urljoin(base, a["href"])
    for a in soup.find_all("a", href=True):
        txt = norm(a.get_text(" ", strip=True))
        if txt in {"kovetkezo", "tovabb", "next", "»", "›", ">"} or txt.startswith("kovetkezo"):
            return urljoin(base, a["href"])
    return None


def scrape_category(session, cat: dict, settings: dict, pages: int) -> tuple[list[Ad], list[str]]:
    keyfn = MODEL_FNS[cat["model"]]
    notes: list[str] = []
    ads: list[Ad] = []
    for start in cat["urls"]:
        url, n = start, 0
        while url and n < pages:
            if n or ads:
                polite_sleep(settings)
            try:
                r = http_get(session, url)
            except Exception as e:
                notes.append(f"Letöltési hiba ({url}): {e}")
                break
            if r.status_code != 200:
                notes.append(f"HTTP {r.status_code} ({url}) – ha 403/429: az oldal valószínűleg blokkolja ezt a gépet/IP-t")
                break
            soup = BeautifulSoup(r.content, "html.parser")
            found = parse_listing(soup, url, settings)
            if not found:
                title = soup.title.get_text(strip=True) if soup.title else "?"
                notes.append(f"0 hirdetés a(z) {url} oldalon (oldalcím: {title!r}) – más oldalszerkezet vagy védelmi oldal?")
            ads.extend(found)
            url, n = find_next(soup, url), n + 1
    seen, out = set(), []
    for ad in ads:
        if ad.ad_id in seen:
            continue
        seen.add(ad.ad_id)
        ad.key = keyfn(norm(ad.title))
        out.append(ad)
    return out, notes


# -------------------------------------------------- hirdetés-részletek --------

REGION_SELECTORS = ["[class*=rtif]", "[class*=description]", "[itemprop=description]", "article", "main"]
SHIP_WORDS = {
    "személyes átvétel": r"szemelyes",
    "Foxpost": r"foxpost",
    "GLS": r"\bgls\b",
    "MPL": r"\bmpl\b",
    "csomagautomata": r"csomagautomat|csomagpont|packeta|easybox",
    "futár": r"futar|\bdpd\b|\bdhl\b|hazhoz",
    "postázás": r"postaz|postai\b",
}


def parse_rating(t: str) -> tuple[int, int] | None:
    """t: normalizált oldalszöveg. Visszaad (pozitív, negatív) értékelésszámot, ha felismerhető."""
    pos = re.search(r"(\d+)\s*(?:db\s*)?pozitiv|pozitiv\w*\s*[:=(]?\s*\+?\s*(\d+)", t)
    neg = re.search(r"(\d+)\s*(?:db\s*)?negativ|negativ\w*\s*[:=(]?\s*-?\s*(\d+)", t)
    if pos:
        p = int(pos.group(1) or pos.group(2))
        n = int(neg.group(1) or neg.group(2)) if neg else 0
        return p, n
    m = re.search(r"ertekel\w*\D{0,25}\+\s*(\d+)\D{0,12}[-−–]\s*(\d+)", t)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


def parse_shipping(full_n: str, region_n: str) -> list[str]:
    parts = [region_n]
    for m in re.finditer(r"(atvetel|szallitas|postazas|csomagkuldes)", full_n):
        parts.append(full_n[max(0, m.start() - 40):m.start() + 200])
    blob = " ".join(parts)
    return [label for label, pat in SHIP_WORDS.items() if re.search(pat, blob)]


def fetch_detail(session, url: str, settings: dict) -> dict:
    r = http_get(session, url)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    soup = BeautifulSoup(r.content, "html.parser")
    full = soup.get_text(" ", strip=True)
    region, used = full, "body"
    sels = ([settings["detail_selector"]] if settings.get("detail_selector") else []) + REGION_SELECTORS
    for s in sels:
        el = soup.select_one(s)
        if el is not None and len(el.get_text(strip=True)) > 40:
            region, used = el.get_text(" ", strip=True), s
            break
    full_n, region_n = norm(full), norm(region)
    return {
        "region": region, "region_sel": used, "full": full,
        "rating": parse_rating(full_n),
        "shipping": parse_shipping(full_n, region_n),
        "rating_context": [full_n[max(0, m.start() - 60):m.start() + 120] for m in re.finditer("ertekel", full_n)][:3],
    }


# ------------------------------------------------------------- piac -----------

def market_by_key(state: dict, settings: dict, at: datetime) -> dict[str, dict]:
    cutoff = at - timedelta(days=settings.get("market_window_days", 14))
    groups: dict[str, list[int]] = defaultdict(list)
    for a in state["ads"].values():
        if a.get("key") and a.get("price") and datetime.fromisoformat(a["last_seen"]) >= cutoff:
            groups[a["key"]].append(a["price"])
    out = {}
    need = settings.get("min_samples", 5)
    for key, prices in groups.items():
        if len(prices) < need:
            continue
        m0 = statistics.median(prices)
        kept = [p for p in prices if 0.5 * m0 <= p <= 1.6 * m0]
        if len(kept) >= need:
            out[key] = {"median": statistics.median(kept), "n": len(kept)}
    return out


# ------------------------------------------------------ állapot, értesítés ----

def load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
        s.setdefault("ads", {})
        return s
    except (FileNotFoundError, json.JSONDecodeError):
        return {"ads": {}}


def save_state(path: str, state: dict, at: datetime) -> None:
    cutoff = at - timedelta(days=45)
    state["ads"] = {k: v for k, v in state["ads"].items()
                    if datetime.fromisoformat(v["last_seen"]) >= cutoff}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=0, sort_keys=True)
    os.replace(tmp, path)


def send(cfg: dict, text: str, url: str | None) -> None:
    print(text + "\n")
    n = cfg.get("notify") or {}
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or (n.get("telegram") or {}).get("bot_token")
    chat = os.environ.get("TELEGRAM_CHAT_ID") or (n.get("telegram") or {}).get("chat_id")
    if token and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": text}, timeout=15).raise_for_status()
        except Exception as e:
            log.warning("Telegram hiba: %s", e)
    topic = os.environ.get("NTFY_TOPIC") or (n.get("ntfy") or {}).get("topic")
    if topic:
        try:
            headers = {"Click": url} if url and url.isascii() else {}
            requests.post(f"https://ntfy.sh/{topic}", data=text.encode("utf-8"),
                          headers=headers, timeout=15).raise_for_status()
        except Exception as e:
            log.warning("ntfy hiba: %s", e)


def build_message(cfg_s: dict, ad: Ad, market: dict, disc: float, detail: dict | None, notes: list[str]) -> str:
    if disc >= cfg_s.get("suspicious_percent", 45) / 100:
        head = "⚠️ Gyanúsan olcsó (csalás/zárolt lehet!)"
    elif disc >= cfg_s.get("great_percent", 18) / 100:
        head = "🔥🔥 Nagyon jó deal"
    else:
        head = "🔥 Jó deal"
    lines = [f"{head} – {ad.key}", ad.title,
             f"💰 {fmt(ad.price)}  |  medián: {fmt(market['median'])}  (−{disc * 100:.0f}%, {market['n']} hirdetés alapján)"]
    if detail:
        r = detail["rating"]
        lines.append(f"⭐ Eladó: {r[0]} pozitív / {r[1]} negatív" if r else "⭐ Eladó értékelése: nem olvasható ki")
        lines.append("📦 Átvétel: " + (", ".join(detail["shipping"]) if detail["shipping"] else "nincs egyértelműen megadva"))
    for n in notes:
        lines.append(n)
    lines.append(ad.url)
    return "\n".join(lines)


def judge_detail(settings: dict, detail: dict) -> str | None:
    """None = rendben, különben az elutasítás oka."""
    why = bad_reason(detail["region"], settings.get("extra_exclude"))
    if why:
        return f"a leírásban: '{why}'"
    r = detail["rating"]
    if r:
        pos, neg = r
        if pos < settings.get("min_seller_positive", 5):
            return f"kevés pozitív értékelés ({pos})"
        if pos + neg and neg / (pos + neg) > settings.get("max_negative_ratio", 0.05):
            return f"sok negatív értékelés ({neg}/{pos + neg})"
    elif settings.get("require_rating", False):
        return "az értékelés nem olvasható ki"
    need = settings.get("require_pickup_any") or []
    if need and not any(norm(n) in norm(" ".join(detail["shipping"])) for n in need):
        return f"nincs a kért átvételi mód ({', '.join(need)})"
    return None


# ------------------------------------------------------------- fő futás -------

def run_once(cfg: dict, state_path: str, dry: bool) -> int:
    s = cfg.get("settings", {})
    session = requests.Session()
    at = now()
    state = load_state(state_path)
    scanned: list[Ad] = []
    problems = 0

    for i, cat in enumerate(cfg["categories"]):
        if i:
            polite_sleep(s)
        ads, notes = scrape_category(session, cat, s, s.get("max_pages", 3))
        for n in notes:
            log.warning("[%s] %s", cat["name"], n)
        problems += bool(notes) and not ads
        extra = (s.get("extra_exclude") or []) + (cat.get("extra_exclude") or [])
        kept = 0
        for ad in ads:
            if not ad.key or not ad.price or ad.price < s.get("min_valid_price", 5000):
                continue
            if bad_reason(ad.title, extra):
                continue
            kept += 1
            old = state["ads"].get(ad.ad_id, {})
            state["ads"][ad.ad_id] = {
                "key": ad.key, "price": ad.price, "title": ad.title, "url": ad.url,
                "first_seen": old.get("first_seen", at.isoformat()), "last_seen": at.isoformat(),
                "notified_price": old.get("notified_price"),
            }
            scanned.append(ad)
        log.info("[%s] %d hirdetés, ebből %d értékelhető", cat["name"], len(ads), kept)

    if problems == len(cfg["categories"]):
        log.error("Egyik kategóriából sem sikerült hirdetést olvasni – lásd a fenti figyelmeztetéseket.")
        return 1

    market = market_by_key(state, s, at)
    deal_min = s.get("deal_percent", 10) / 100
    cands = []
    for ad in scanned:
        m = market.get(ad.key)
        if not m:
            continue
        disc = 1 - ad.price / m["median"]
        if disc < deal_min:
            continue
        prev = state["ads"][ad.ad_id].get("notified_price")
        if prev and ad.price > prev * 0.95:
            continue
        cands.append((disc, ad, m))
    cands.sort(key=lambda x: -x[0])
    log.info("%d modell van elég adattal a piaci számításhoz, %d jelölt", len(market), len(cands))

    alerts, fetches = 0, 0
    for disc, ad, m in cands:
        if alerts >= s.get("max_alerts_per_run", 10):
            break
        detail, notes = None, []
        if fetches < s.get("max_detail_fetches", 12):
            polite_sleep(s)
            fetches += 1
            try:
                detail = fetch_detail(session, ad.url, s)
                why = judge_detail(s, detail)
                if why:
                    log.info("Kihagyva: %s – %s", ad.title[:60], why)
                    state["ads"][ad.ad_id]["notified_price"] = ad.price  # ne ellenőrizzük újra ugyanennél az árnál
                    continue
            except Exception as e:
                notes.append(f"(a hirdetés részletei nem érhetők el: {e})")
        else:
            notes.append("(részletes ellenőrzés ebben a körben nem fért bele)")
        send(cfg, build_message(s, ad, m, disc, detail, notes), ad.url) if not dry else print(
            "[dry-run] " + build_message(s, ad, m, disc, detail, notes) + "\n")
        state["ads"][ad.ad_id]["notified_price"] = ad.price
        alerts += 1

    if not dry:
        save_state(state_path, state, at)
    log.info("Kész: %d értesítés.", alerts)
    return 0


def diagnose(cfg: dict) -> int:
    s = cfg.get("settings", {})
    session = requests.Session()
    for cat in cfg["categories"]:
        print("=" * 78)
        print(f"KATEGÓRIA: {cat['name']}  (modell-felismerő: {cat['model']})")
        ads, notes = scrape_category(session, cat, s, pages=1)
        for n in notes:
            print("  ! " + n)
        print(f"  Talált hirdetés az 1. oldalon: {len(ads)}")
        for ad in ads[:12]:
            flag = bad_reason(ad.title, (s.get("extra_exclude") or []) + (cat.get("extra_exclude") or []))
            print(f"   - {fmt(ad.price):>11} | key={ad.key or '—':<28} | {'KIZÁRVA: ' + flag if flag else 'ok':<18} | {ad.title[:55]}")
        keys = Counter(a.key for a in ads if a.key)
        print(f"  Felismert modellek: {dict(keys.most_common(8))}")
        print(f"  Felismerve: {sum(keys.values())}/{len(ads)} hirdetés")
        probe = [a for a in ads if a.key][:2]
        for ad in probe:
            polite_sleep(s)
            print(f"  --- Részletoldal-teszt: {ad.url}")
            try:
                d = fetch_detail(session, ad.url, s)
            except Exception as e:
                print(f"      hiba: {e}")
                continue
            print(f"      leírás-terület: {d['region_sel']} ({len(d['region'])} karakter)")
            print(f"      leírás eleje: {d['region'][:160]!r}")
            print(f"      értékelés felismerve: {d['rating']}")
            for c in d["rating_context"]:
                print(f"        környezet: …{c}…")
            print(f"      átvételi módok: {d['shipping']}")
            print(f"      kizáró szó a leírásban: {bad_reason(d['region'])}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--config", default="config.yaml")
    ap.add_argument("--state", default="state.json")
    ap.add_argument("--diagnose", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    with open(a.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    for cat in cfg["categories"]:
        cat["urls"] = [u for u in cat.get("urls", []) if u and not u.startswith("IDE")]
    if a.diagnose:
        sys.exit(diagnose(cfg))
    if a.loop:
        while True:
            run_once(cfg, a.state, a.dry_run)
            time.sleep(cfg.get("settings", {}).get("interval_minutes", 20) * 60 + random.uniform(0, 90))
    sys.exit(run_once(cfg, a.state, a.dry_run))


if __name__ == "__main__":
    main()
