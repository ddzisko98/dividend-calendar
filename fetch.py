#!/usr/bin/env python3
"""Збирає дивіденди та біржі -> site/data.json. Запуск: python fetch.py"""
import json, math, os, re, sys, time, datetime as dt, urllib.request, urllib.parse
import logging
import yfinance as yf
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

ROOT = os.path.dirname(os.path.abspath(__file__))
P = lambda *a: os.path.join(ROOT, *a)
UA = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}


def clean(o):
    """NaN/Infinity роблять data.json невалідним для браузера (сайт тоді не відкривається), тож міняємо їх на null."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    return o

def save_data(out):
    json.dump(clean(out), open(P("site", "data.json"), "w"), ensure_ascii=False, indent=1, allow_nan=False)

def finite_price(p):
    try:
        p = float(p)
        return p if (math.isfinite(p) and p > 0) else None
    except Exception:
        return None

def http(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=UA), timeout=25) as r:
        return json.load(r)


# ---- біржі: повертають {SYMBOL: verified_stock_flag} ----
BINANCE_PROXY = "https://dividend-calendar.cryptodzis.workers.dev/api/binance"

def binance():
    try:  # напряму (працює з дому), інакше — через наш проксі на Cloudflare (з GitHub)
        d = http("https://fapi.binance.com/fapi/v1/exchangeInfo")
        out = {}
        for s in d["symbols"]:
            ct = str(s.get("contractType", "")).upper()
            if s.get("quoteAsset") == "USDT" and s.get("status") == "TRADING" and "PERPETUAL" in ct:
                sub = [x.upper() for x in s.get("underlyingSubType", [])]
                out[s["baseAsset"]] = ct.startswith("TRADIFI") or "TRADFI" in sub or "TRADIFI" in sub
        return out
    except Exception as e:
        print("Binance напряму не вийшло:", str(e)[:80], "-> проксі")
        last = None
        for i in range(3):   # проксі інколи відповідає помилкою тимчасово, тож пробуємо до трьох разів
            try:
                d = http(BINANCE_PROXY)
                if isinstance(d, dict) and "error" in d:
                    raise RuntimeError("проксі: " + json.dumps(d, ensure_ascii=False)[:200])
                return d
            except Exception as e2:
                last = e2
                print(f"Binance проксі, спроба {i+1}/3:", _err(e2))
                time.sleep(6)
        raise last

def grvt():
    d = http("https://market-data.grvt.io/full/v1/all_instruments", {"is_active": True, "kinds": ["PERPETUAL"]})
    out = {}
    for i in d.get("result", []):
        base = i.get("base") or i.get("instrument", "").split("_")[0]
        if base:
            out[base.upper()] = False
    return out

def apex():
    d = http("https://omni.apex.exchange/api/v3/symbols")["data"]
    cfg = d.get("contractConfig", d)
    out = {}
    for c in cfg.get("perpetualContract", []):
        sym = c.get("symbol") or c.get("crossSymbolName") or ""
        if sym:
            out[sym.split("-")[0].replace("USDT", "").upper()] = False
    return out

# ---- запити до бірж: напряму, а якщо не вийшло (блок США) — через проксі на Cloudflare ----
PROXY_BASE = BINANCE_PROXY.rsplit("/api/", 1)[0]

def _err(e):
    body = ""
    try:
        body = e.read().decode("utf8", "replace")[:120].replace("\n", " ")
    except Exception:
        pass
    return (str(e)[:60] + (" | " + body if body else ""))

def jget(url, proxy_first=False):
    px = PROXY_BASE + "/api/x?u=" + urllib.parse.quote(url, safe="")
    order = [px, url] if proxy_first else [url, px]
    errs = []
    for u in order:
        try:
            return http(u)
        except Exception as e:
            errs.append(("проксі: " if u == px else "напряму: ") + _err(e))
    raise RuntimeError("; ".join(errs))

ANN_DIAG = {}

STOCK_WORDS = ("stock", "equit", "rwa", "tradfi", "tradifi", "xstock")

def stock_marker(rec):
    """True: схоже на акцію/TradFi; False: поле є і каже, що це не акція; None: поля немає взагалі."""
    seen = False
    for k in ("isRwa", "symbolType", "instCategory", "assetType", "category", "contractCategory"):
        v = rec.get(k)
        if v in (None, "", []):
            continue
        seen = True
        v = str(v).strip().lower()
        if k == "instCategory":      # OKX: 3 = акції
            if v == "3":
                return True
            continue
        if k == "isRwa":
            if v in ("yes", "true", "1"):
                return True
            continue
        if any(w in v for w in STOCK_WORDS):
            return True
    return False if seen else None

FIELD_DIAG = {}

def note_fields(name, recs, marks):
    from collections import Counter
    FIELD_DIAG[name] = {"поля": sorted(recs[0].keys())[:40] if recs else [],
                        "маркер акції": dict(Counter(str(m) for m in marks))}

BYBIT_HOSTS = ["https://api.bybit.com", "https://api.bytick.com"]   # bytick: офіційний запасний домен Bybit

def bget(path, proxy_first=False):
    errs = []
    for h in BYBIT_HOSTS:
        try:
            return jget(h + path, proxy_first=proxy_first)
        except Exception as e:
            errs.append(h.split("//")[1] + ": " + str(e)[:150])
    raise RuntimeError(" || ".join(errs))

def bybit():
    out, recs, marks, cur = {}, [], [], ""
    for _ in range(6):
        d = bget("/v5/market/instruments-info?category=linear&limit=1000" + (f"&cursor={urllib.parse.quote(cur)}" if cur else ""))
        r = d["result"]
        for i in r.get("list", []):
            if i.get("status") == "Trading" and "perpetual" in str(i.get("contractType", "")).lower():
                m = stock_marker(i); recs.append(i); marks.append(m)
                out[str(i["baseCoin"]).upper()] = m
        cur = r.get("nextPageCursor") or ""
        if not cur:
            break
    note_fields("Bybit", recs, marks)
    return out

def bitget():
    d = jget("https://api.bitget.com/api/v2/mix/market/contracts?productType=USDT-FUTURES")
    out, recs, marks = {}, [], []
    for i in d.get("data", []):
        if str(i.get("symbolStatus", "normal")).lower() in ("normal", "listed", "online"):
            m = stock_marker(i); recs.append(i); marks.append(m)
            out[str(i["baseCoin"]).upper()] = m
    note_fields("Bitget", recs, marks)
    return out

def okx():
    d = jget("https://www.okx.com/api/v5/public/instruments?instType=SWAP")
    out, recs, marks = {}, [], []
    for i in d.get("data", []):
        if i.get("state") == "live" and str(i.get("instId", "")).endswith("-USDT-SWAP"):
            m = stock_marker(i); recs.append(i); marks.append(m)
            out[i["instId"].split("-")[0].upper()] = m
    note_fields("OKX", recs, marks)
    return out


# ---- анонси бірж: беремо заголовки за останні тижні, шукаємо тікер + слово dividend ----
DIV_RE = re.compile(r"dividend|ex-div|special funding|corporate action|capital gain|дивіденд", re.I)

def _ts(x):
    try:
        x = float(x)
        return int(x / 1000) if x > 1e11 else int(x)
    except Exception:
        return 0

def ann_binance(cats):
    out = []
    for c in cats:
        n = 0
        for page in (1, 2):
            d = jget(f"https://www.binance.com/bapi/composite/v1/public/cms/article/catalog/list/query?catalogId={c}&pageNo={page}&pageSize=50", proxy_first=True)
            data = d.get("data") or {}
            arts = list(data.get("articles") or [])               # так відповідає Binance зараз
            for cat in data.get("catalogs") or []:               # запасна форма відповіді
                arts += cat.get("articles", [])
            n += len(arts)
            for a in arts:   # дата публікації в списку часто порожня (null): тоді ts=0, і такий анонс не відсікається за віком
                out.append({"ex": "Binance", "title": a.get("title", ""), "ts": _ts(a.get("releaseDate") or a.get("publishDate")),
                            "url": "https://www.binance.com/en/support/announcement/" + str(a.get("code", ""))})
        ANN_DIAG[f"Binance:{c}"] = {"статей": n, "код": d.get("code"), "повідомлення": str(d.get("message") or d.get("messageDetail"))[:100]}
    return out

def ann_bybit(types):
    out = []
    for t in types:
        d = bget(f"/v5/announcements/index?locale=en-US&type={t}&limit=50&page=1", proxy_first=True)
        for a in (d.get("result") or {}).get("list", []):
            out.append({"ex": "Bybit", "title": a.get("title", "") + " " + a.get("description", ""),
                        "ts": _ts(a.get("dateTimestamp") or a.get("startDateTimestamp")), "url": a.get("url", "")})
    return out

def ann_okx(types):
    """OKX ділить анонси на категорії, і стаття про дивіденд може бути не в «останніх». Беремо всі категорії, до 4 сторінок кожна."""
    out, info, tl = [], {}, []
    try:
        d = jget("https://www.okx.com/api/v5/support/announcement-types")
        tl = [x.get("annType") for x in d.get("data", []) if x.get("annType")]
    except Exception as e:
        ANN_DIAG["OKX типи"] = str(e)[:100]
    for t in list(dict.fromkeys(tl + [""])):          # "" = запит без категорії
        n = 0
        for page in range(1, 5):
            try:
                d = jget("https://www.okx.com/api/v5/support/announcements?page=%d" % page + ("&annType=" + urllib.parse.quote(t) if t else ""))
            except Exception as e:
                ANN_DIAG["OKX:" + (t or "усі")] = str(e)[:100]
                break
            blocks, got = d.get("data", []), 0
            for blk in blocks:
                for a in blk.get("details", []):
                    out.append({"ex": "OKX", "title": a.get("title", ""), "ts": _ts(a.get("pTime")), "url": a.get("url", "")})
                    got += 1
            n += got
            try:
                tp = int((blocks[0].get("totalPage") if blocks else 0) or 0)
            except Exception:
                tp = 0
            if got == 0 or page >= tp:
                break
        info[t or "усі"] = n
    ANN_DIAG["OKX категорії"] = info
    return out

def ann_bitget(types):
    out, last = [], None
    for t in types:
        for q in (f"annType={t}&limit=20", f"annType={t}", ""):
            try:
                d = jget("https://api.bitget.com/api/v2/public/annoucements?language=en_US" + ("&" + q if q else ""))
                break
            except Exception as e:
                last, d = e, None
        if d is None:
            raise last
        for a in d.get("data", []) or []:
            out.append({"ex": "Bitget", "title": a.get("annTitle", "") + " " + a.get("annDesc", ""),
                        "ts": _ts(a.get("cTime")), "url": a.get("annUrl", "")})
        if not types:
            break
    return out

ANN_DEFAULTS = {
    "Binance": (ann_binance, [49, 93, 48, 161]),
    "Bybit": (ann_bybit, ["latest_bybit_news", "product_updates", "other"]),
    "OKX": (ann_okx, ["announcements-latest-announcements"]),
    "Bitget": (ann_bitget, ["latest_news", "product_updates"]),
}

def collect_announcements(cfg, today):
    """Повертає (список анонсів про дивіденди, імена бірж, у яких запит не вдався)."""
    window = int(cfg.get("announce_days", 60))
    cutoff = int((dt.datetime.combine(today, dt.time()) - dt.timedelta(days=window)).replace(tzinfo=dt.timezone.utc).timestamp())
    items, failed = [], []
    for name, (fn, default) in ANN_DEFAULTS.items():
        if name in set(cfg.get("skip_exchanges", [])):
            continue
        types = cfg.get("announce_types", {}).get(name, default)
        try:
            got = [a for a in fn(types) if a["ts"] == 0 or a["ts"] >= cutoff]
            div, k = [], set()
            for a in got:
                if DIV_RE.search(a["title"]) and (a["url"] or a["title"]) not in k:
                    k.add(a["url"] or a["title"]); div.append(a)
            print(f"Анонси {name}: {len(got)} за {window} дн., про дивіденди: {len(div)}", {k: v for k, v in ANN_DIAG.items() if k.startswith(name)} or "")
            for a in div[:14]:
                print("   •", a["title"].strip()[:110])
            seen = {(x["ex"], x["url"] or x["title"]) for x in items}
            items += [x for x in div if (x["ex"], x["url"] or x["title"]) not in seen]
        except Exception as e:
            print(f"Анонси {name} ПОМИЛКА:", str(e)[:140])
            failed.append(name)
    for m in cfg.get("manual_announcements", []):     # посилання, які автопошук міг не побачити
        if m.get("url") and not any(x["url"] == m["url"] for x in items):
            items.append({"ex": m.get("ex", "?"), "title": m.get("title", ""), "ts": 0, "url": m["url"], "manual": True})
    return items, failed

def _article_text(d):
    """Текст анонсу Binance: поле body буває рядком JSON (редактор) або простим текстом."""
    body = (d.get("data") or {}).get("body")
    if not body:
        return ""
    try:
        obj = json.loads(body) if isinstance(body, str) else body
    except Exception:
        return str(body)
    parts = []
    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("text"), str):
                parts.append(x["text"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(obj)
    return " ".join(parts) if parts else str(body)

SNAP_RE = re.compile(r"Users with (.{2,300}?) holdings on the record date snapshot at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) \(UTC\)")

def bstocks_dates(items, today, limit=5):
    """Анонси bStocks містять час знімка власників: 20:00 за Нью-Йорком напередодні ex-дати.
    Звідси виводимо ex-дату для кожного тікера (це висновок із часу знімка, а не пряма цитата)."""
    from zoneinfo import ZoneInfo
    ny, out = ZoneInfo("America/New_York"), {}
    cands = [a for a in items if a["ex"] == "Binance" and "bstock" in a["title"].lower() and "dividend" in a["title"].lower()][:limit]
    for a in cands:
        code = a["url"].rsplit("/", 1)[-1]
        try:
            d = jget("https://www.binance.com/bapi/composite/v1/public/cms/article/detail/query?articleCode=" + code, proxy_first=True)
        except Exception as e:
            print("Binance bStocks: не вдалося відкрити анонс:", str(e)[:120])
            continue
        text = re.sub(r"\s+", " ", _article_text(d))
        found = 0
        for m in SNAP_RE.finditer(text):
            snap = dt.datetime.strptime(m.group(2), "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)
            loc = snap.astimezone(ny)
            if loc.hour != 20:      # очікуємо 20:00 ET; інший час не трактуємо
                continue
            ex = (loc + dt.timedelta(days=1)).date().isoformat()
            for tok in re.findall(r"[A-Z0-9]+", m.group(1)):
                if tok.endswith("B") and len(tok) > 2:
                    out.setdefault(tok[:-1], ex); found += 1
        print(f"Binance bStocks: тікерів із датою знімка: {found} (анонс {code[:8]}…, текст {len(text)} символів)")
    return out

MONTHS = {m: i + 1 for i, m in enumerate("january february march april may june july august september october november december".split())}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
_MN = "|".join(sorted(MONTHS, key=len, reverse=True))
ISO_RE = re.compile(r"(?<!\d)(20\d\d)-(\d\d)-(\d\d)(?!\d)")
MDY_RE = re.compile(rf"\b({_MN})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", re.I)
DMY_RE = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MN})\.?,?\s+(20\d\d)\b", re.I)

def text_dates(text):
    """Усі дати, які згадано в тексті анонсу (ISO, «December 15, 2026», «15 December 2026»)."""
    out = set()
    def add(y, m, d):
        try:
            out.add(dt.date(int(y), int(m), int(d)).isoformat())
        except Exception:
            pass
    for y, m, d in ISO_RE.findall(text or ""):
        add(y, m, d)
    for mo, d, y in MDY_RE.findall(text or ""):
        add(y, MONTHS[mo.lower()], d)
    for d, mo, y in DMY_RE.findall(text or ""):
        add(y, MONTHS[mo.lower()], d)
    return out

ANN_META = {}      # url -> {"d": [дати з тексту]}: щоб не відкривати кожен анонс щоразу і знати, до якої виплати він належить

def annotate_meta(items, limit=40):
    """Для кожного анонсу про дивіденд запам'ятовує дати з його тексту. Невдалі спроби не кешуємо, щоб повторити наступного разу."""
    keep, n = {}, 0
    for a in items:
        u = a.get("url")
        if not u or a.get("manual"):
            continue
        m = ANN_META.get(u)
        if m is None and n < limit:
            n += 1
            txt = ann_full_text(a)
            if txt:
                m = {"d": sorted(text_dates(a["title"] + " " + txt))[:40]}
        if m is not None:
            keep[u] = m
    ANN_META.clear()
    ANN_META.update(keep)

def paid_recently(ev, sym, items, today):
    """Оцінка не має сенсу, якщо недавно вже була виплата (за анонсами бірж): так було з SKHYNIX/SAMSUNG у грудні після листопадової виплати."""
    if not ev.get("estimated"):
        return None
    try:
        d0 = dt.date.fromisoformat(ev["date"])
        ds = sorted(dt.date.fromisoformat(x) for x in (ev.get("basis") or []))
    except Exception:
        return None
    gaps = sorted((b - a).days for a, b in zip(ds, ds[1:]))
    med = gaps[len(gaps) // 2] if gaps else 999
    if med <= 45:      # щомісячні платники: оцінка «минула + 30 днів» нормальна
        return None
    quiet = max(45, int(med * 0.5))
    pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(sym) + (r"(?:USDT|USDC)(?![A-Za-z0-9])" if len(sym) <= 2 else r"(?:USDT|USDC)?(?![A-Za-z0-9])"))
    best = None
    for a in items:
        if not pat.search(a["title"]):
            continue
        dates = text_dates(a["title"]) | {x for x in ANN_META.get(a["url"], {}).get("d", []) if _valid(x)}
        for x in dates:
            d = dt.date.fromisoformat(x)
            if d <= today and 0 <= (d0 - d).days < quiet and (best is None or d > best):
                best = d
    return best.isoformat() if best else None

def match_announcements(sym, ev_date, items):
    pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(sym) + (r"(?:USDT|USDC)(?![A-Za-z0-9])" if len(sym) <= 2 else r"(?:USDT|USDC)?(?![A-Za-z0-9])"))
    try:
        d0 = dt.date.fromisoformat(ev_date)
    except Exception:
        return []
    res = []
    for a in items:
        if not pat.search(a["title"]):
            continue
        if not a.get("manual"):
            # Анонс належить цій виплаті лише якщо в ньому є дата поруч з ex-датою (±3 дні).
            # Інакше до майбутньої виплати чіплялися б анонси минулих (так було з SKHYNIX).
            dates = text_dates(a["title"]) | {x for x in ANN_META.get(a["url"], {}).get("d", []) if _valid(x)}
            if dates:
                if not any(abs((dt.date.fromisoformat(x) - d0).days) <= 3 for x in dates):
                    continue
            elif a["ts"]:
                gap = (d0 - dt.datetime.fromtimestamp(a["ts"], dt.timezone.utc).date()).days   # скільки днів від анонсу до ex-дати
                if not (-10 <= gap <= 21):
                    continue
            else:
                continue       # ні дат у тексті, ні часу публікації: не прив'язуємо, щоб не чіпляти чужі виплати
        res.append({"ex": a["ex"], "title": a["title"].strip()[:200], "url": a["url"], "ts": a["ts"],
                    "kind": "bStocks" if "bstock" in a["title"].lower() else ""})
    return res

def _valid(x):
    try:
        dt.date.fromisoformat(x); return True
    except Exception:
        return False

FETCHERS = {"Binance": binance, "Bitget": bitget, "Bybit": bybit, "OKX": okx}


# ---- суми дивідендів з самих анонсів бірж ----
def tget(url, proxy_first=False):
    """Текст сторінки (не JSON): напряму, а якщо не вийшло, через наш проксі."""
    px = PROXY_BASE + "/api/x?u=" + urllib.parse.quote(url, safe="")
    errs = []
    for u in ([px, url] if proxy_first else [url, px]):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read(2_000_000).decode("utf8", "replace")
        except Exception as e:
            errs.append(("проксі: " if u == px else "напряму: ") + _err(e))
    raise RuntimeError("; ".join(errs))

def html_to_text(h):
    import html as _h
    h = re.sub(r"(?is)<(style|noscript)\b.*?</\1>", " ", h)
    h = h.replace('\\"', '"').replace("\\n", " ")   # сторінки-SPA кладуть текст у JSON
    h = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: m.group(0) if 0xD800 <= int(m.group(1), 16) <= 0xDFFF else chr(int(m.group(1), 16)), h)
    h = re.sub(r"<[^>]+>", " ", h)
    return re.sub(r"\s+", " ", _h.unescape(h)).strip()

TEXT_CACHE, FETCH_LEFT = {}, [90]       # текст анонсу тягнемо один раз за запуск і не більше 90 разів

def ann_url_variants(a):
    u = a["url"]
    out = [u]
    if "okx.com/help/" in u:        # у OKX мовні варіанти сторінки відображаються по-різному
        out += [u.replace("okx.com/help/", "okx.com/en-us/help/"), u.replace("okx.com/help/", "okx.com/en-us/help/").replace("/en-us/", "/")]
    return list(dict.fromkeys(out))

def ann_full_text(a):
    key = a.get("url") or a["title"]
    if key in TEXT_CACHE:
        return TEXT_CACHE[key]
    txt, why = "", ""
    if FETCH_LEFT[0] > 0 and a.get("url"):
        FETCH_LEFT[0] -= 1
        try:
            if a["ex"] == "Binance":
                code = a["url"].rsplit("/", 1)[-1]
                d = jget("https://www.binance.com/bapi/composite/v1/public/cms/article/detail/query?articleCode=" + code, proxy_first=True)
                txt = re.sub(r"\s+", " ", _article_text(d))
                pub = (d.get("data") or {}).get("publishDate") or (d.get("data") or {}).get("releaseDate")
                if not a.get("ts") and isinstance(pub, (int, float)) and pub > 0:
                    a["ts"] = int(pub / 1000) if pub > 1e11 else int(pub)
            else:
                for u in ann_url_variants(a):
                    try:
                        t = html_to_text(tget(u))
                    except Exception as e:
                        why = str(e)[:110]
                        continue
                    if len(t) > len(txt):
                        txt = t
                    if re.search(r"per share", t, re.I):
                        break
        except Exception as e:
            why = str(e)[:110]
        has = bool(re.search(r"per share", txt, re.I))
        print(f"Текст анонсу {a['ex']}: {len(txt)} символів, є «per share»: {'так' if has else 'ні'}" + (f", помилка: {why}" if why and not txt else "") + f" ({a['url'][-48:]})")
        if why and not txt:
            ANN_DIAG["текст " + a["ex"]] = why
    TEXT_CACHE[key] = txt
    return txt

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CUR = r"(?<![A-Za-z])(?:US\$|USDT|USD|\$|KRW|Korean Won|HK\$|HKD|JPY|yen|EUR|GBP|CNY|RMB|TWD|NT\$|INR|BRL)(?![A-Za-z])"
_SEP = r"\s*(?:to|and|-|‐|‑|‒|–|—|―|−|~)\s*"
_GAP = r"(?:[A-Za-z\-]+\s+){0,3}?"
AMT_PATS = [
    ("r",  re.compile(rf"({_CUR})\s*({_NUM}){_SEP}(?:{_CUR}\s*)?({_NUM})\s*{_GAP}per share", re.I)),
    ("r2", re.compile(rf"({_NUM}){_SEP}({_NUM})\s*({_CUR})\s*{_GAP}per share", re.I)),
    ("s",  re.compile(rf"({_CUR})\s*({_NUM})\s*{_GAP}per share", re.I)),
    ("s2", re.compile(rf"({_NUM})\s*({_CUR})\s*{_GAP}per share", re.I)),
    ("e",  re.compile(rf"per share\s*(?:of|is|:|=|at|was)?\s*({_CUR})\s*({_NUM})", re.I)),
    ("e2", re.compile(rf"per share\s*(?:of|is|:|=|at|was)?\s*({_NUM})\s*({_CUR})", re.I)),
]
PCT_RE = re.compile(r"(?:equivalent to|equals?|approximately|about|adjustment(?: rate| ratio)?(?: of| is|:)?|special funding(?: rate| fee)?(?: of| is|:)?)\s*(?:approximately|about|around)?\s*(-?\d+(?:\.\d+)?)\s*%", re.I)
CUR_MAP = {"US$": "USD", "$": "USD", "USDT": "USD", "KOREAN WON": "KRW", "HK$": "HKD", "YEN": "JPY", "RMB": "CNY", "NT$": "TWD"}

def _n(x):
    return float(x.replace(",", ""))

def _scan(t):
    best = None
    for kind, rx in AMT_PATS:
        for m in rx.finditer(t):
            g = m.groups()
            try:
                if kind == "r":
                    cur, lo, hi = g[0], _n(g[1]), _n(g[2])
                elif kind == "r2":
                    lo, hi, cur = _n(g[0]), _n(g[1]), g[2]
                elif kind in ("s", "e"):
                    cur, lo, hi = g[0], _n(g[1]), None
                else:
                    lo, cur, hi = _n(g[0]), g[1], None
            except ValueError:
                continue
            if (hi is not None and hi <= lo) or lo <= 0:
                continue
            key = (m.start(), 0 if hi is not None else 1)
            if best is None or key < best[0]:
                best = (key, cur, lo, hi, m)
    res = {}
    if best:
        _, cur, lo, hi, m = best
        cur = CUR_MAP.get(cur.upper(), CUR_MAP.get(cur, cur.upper()))
        ctx = t[max(0, m.start() - 160): m.end() + 160]
        res = {"amount": round((lo + hi) / 2, 4) if hi else lo, "min": lo if hi else None, "max": hi, "currency": cur,
               "approx": bool(re.search(r"estimat|approx|expect|forecast|indicativ|preliminar|≈|~", ctx, re.I))}
    pm = PCT_RE.search(t)
    if pm and 0 < abs(float(pm.group(1))) <= 60:
        res["pct"] = abs(float(pm.group(1)))
    return res

def parse_amount(text, sym):
    """Шукає в тексті анонсу суму дивіденду на акцію (одне число або діапазон) і/або відсоток корекції.
    Якщо в анонсі кілька тікерів, дивимось шматок після нашого тікера, а якщо там суми нема, шматок перед ним."""
    t = re.sub(r"\s+", " ", text or "")
    if not t:
        return None
    spat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(sym) + r"(?:USDT|USDC)?(?![A-Za-z0-9])")
    others = {m.group(1) for m in re.finditer(r"(?<![A-Za-z0-9])([A-Z0-9]{2,15})USDT(?![A-Za-z0-9])", t)} - {sym}
    if not others:
        return _scan(t) or None
    opat = re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(map(re.escape, sorted(others))) + r")USDT(?![A-Za-z0-9])")
    after, before = [], []
    for m in spat.finditer(t):
        nxt = opat.search(t, m.end())
        after.append(t[m.start(): min(nxt.start() if nxt else len(t), m.start() + 400)])
        lo = max([x.end() for x in opat.finditer(t, 0, m.start())] or [0])
        before.append(t[max(lo, m.start() - 260): m.start()])
    r = _scan(" ".join(after))
    if not r.get("amount"):
        r2 = _scan(" ".join(before))
        if r2.get("amount"):
            r = {**r, **{k: v for k, v in r2.items() if k != "pct" or "pct" not in r}}
    return r or None

def enrich_amounts(anns, sym, ev_date, today):
    """Для анонсів поруч з ex-датою відкриває текст і дістає суму."""
    try:
        d0 = dt.date.fromisoformat(ev_date)
    except Exception:
        return
    if not (-5 <= (d0 - today).days <= 14):
        return
    for a in anns:
        if a.get("kind") == "bStocks" or a.get("amt"):
            continue
        r = parse_amount(a["title"] + " . " + ann_full_text(a), sym)
        if r:
            a["amt"] = r

EX_ORDER = {"Binance": 0, "OKX": 1, "Bitget": 2, "Bybit": 3}
ANNOUNCED_KEYS = ("amountMin", "amountMax", "announcedBy", "announcedUrl", "announcedApprox", "yieldMin", "yieldMax", "base")

def revert_announced(ev):
    """Повертає подію до суми з історії (щоб щоразу рахувати від чистої бази)."""
    if "base" not in ev:
        return ev
    out = {k: v for k, v in ev.items() if k not in ANNOUNCED_KEYS}
    out.update(ev["base"])
    return out

def pick_announced(anns):
    c = [a for a in anns if a.get("amt")]
    if not c:
        return None
    # спершу не оцінкові, потім за пріоритетом бірж (Binance першою), потім найсвіжіші
    return sorted(c, key=lambda a: (bool(a["amt"].get("approx")), EX_ORDER.get(a["ex"], 9), -(a.get("ts") or 0)))[0]

ANNOUNCED_LOG = {}

def apply_announced(ev, anns, sym=""):
    """Якщо біржа назвала суму, ставимо її в таблицю. Торішня сума лишається в ev["base"] як орієнтир."""
    ev = revert_announced(ev)
    best = pick_announced(anns)
    if not best:
        return ev
    r, price = best["amt"], finite_price(ev.get("price"))
    cur = (ev.get("currency") or "USD").upper()
    amt = lo = hi = None
    if r.get("amount") and r.get("currency") == cur:
        amt, lo, hi = r["amount"], r.get("min"), r.get("max")
    elif r.get("pct") and price:
        amt = round(price * r["pct"] / 100, 4)
    if amt is None:
        return ev
    if price and amt / price * 100 > 60:
        print(f"Сума з анонсу {best['ex']} для {sym} виглядає неправдоподібно ({amt} при ціні {price}), пропускаю")
        return ev
    old_amt, old_annual = ev.get("amount"), ev.get("annual")
    annual, f = None, None
    if old_amt and old_annual:
        f = old_annual / old_amt
    elif len(ev.get("basis") or []) >= 2:    # частоту беремо з інтервалу між минулими ex-датами
        try:
            ds = sorted(dt.date.fromisoformat(x) for x in ev["basis"])
            gaps = sorted((b - a).days for a, b in zip(ds, ds[1:]))
            f = 365 / gaps[len(gaps) // 2]
        except Exception:
            f = None
    if f and 0.9 <= f <= 12.5 and abs(f - round(f)) < 0.2:
        annual = amt * round(f)       # та сама частота виплат, що й раніше (раз на рік, квартал…); якщо частота невідома, прогноз на рік не вигадуємо
    pc = lambda x: round(x / price * 100, 3) if (x and price) else None
    base = {k: ev.get(k) for k in ("amount", "amountSource", "yield", "annual", "annualYield")}
    ANNOUNCED_LOG[sym] = f"{best['ex']}: {lo}–{hi}" if hi else f"{best['ex']}: {amt}"
    return {**ev, "base": base, "amount": round(amt, 4), "amountSource": "announced", "amountMin": lo, "amountMax": hi,
            "announcedBy": best["ex"], "announcedUrl": best["url"], "announcedApprox": bool(r.get("approx")),
            "annual": round(annual, 4) if annual else None, "yield": pc(amt), "yieldMin": pc(lo), "yieldMax": pc(hi),
            "annualYield": round(annual / price * 100, 2) if (annual and price) else None}

def fast_refresh(pol, where_for, ann_items, ann_failed, bdates, stale, today):
    """Швидкий режим (кожні 30 хв): без Yahoo/Nasdaq/Massive. Бере події минулого повного запуску, оновлює
    списки бірж, анонси та суми з анонсів. Файл не чіпає, якщо нічого не змінилося (щоб не плодити коміти)."""
    path = P("site", "data.json")
    try:
        old = json.load(open(path))
    except Exception:
        print("Швидкий режим: немає site/data.json, потрібен повний запуск")
        return False
    events = []
    for pe in old.get("events", []):
        if pe.get("date", "") < today.isoformat():
            continue
        sym = pe["symbol"]
        ev = revert_announced({k: v for k, v in pe.items() if k not in ("symbol", "yahoo", "exchanges", "announcements")})
        bd = bdates.get(sym)
        if ev.get("estimated") and bd and bd >= today.isoformat():
            ev = {**ev, "date": bd, "estimated": False, "dateSource": "binance"}
        ann = match_announcements(sym, ev["date"], ann_items)
        ann += [x for x in pe.get("announcements", []) if x["ex"] in ann_failed and not any(x["ex"] == y["ex"] for y in ann)]
        enrich_amounts(ann, sym, ev["date"], today)
        if pick_announced(ann):      # ціну оновлюємо лише там, де є сума з анонсу, щоб % був свіжий
            try:
                p, _ = get_price(yf.Ticker(pe.get("yahoo") or sym), {})
                if finite_price(p):
                    ev["price"] = finite_price(p)
            except Exception as e:
                print("Швидкий режим: ціна", sym, "не оновилась:", str(e)[:60])
        ev = apply_announced(ev, ann, sym)
        events.append({"symbol": sym, "yahoo": pe.get("yahoo"), **ev, "exchanges": where_for(sym), "announcements": ann})
    events.sort(key=lambda e: (e["date"], e["symbol"]))
    core = clean({"events": events, "stale_exchanges": stale, "announcements_failed": ann_failed, "ann_meta": ANN_META})
    dump = lambda d: json.dumps(d, sort_keys=True, ensure_ascii=False)
    if dump(core) == dump({k: old.get(k) for k in core}):
        print("Швидкий режим: змін немає, файл не змінюю. Суми з анонсів:", ANNOUNCED_LOG or "немає")
        return True
    out = {**old, **core, "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
           "announce_diag": ANN_DIAG, "exchange_fields": FIELD_DIAG}
    save_data(out)
    print("Швидкий режим: файл оновлено, подій:", len(events), "| суми з анонсів:", ANNOUNCED_LOG or "немає")
    return True


def nasdaq_calendar(days=45):
    """Календар дивідендів Nasdaq (включно з ETF) — запасне джерело, коли Yahoo не дає ex-дату."""
    out, today = {}, dt.datetime.now(dt.timezone.utc).date()
    for i in range(days):
        day = today + dt.timedelta(days=i)
        if day.weekday() > 4:
            continue
        try:
            d = http(f"https://api.nasdaq.com/api/calendar/dividends?date={day.isoformat()}")
            for r in (d.get("data", {}).get("calendar", {}).get("rows") or []):
                sym = (r.get("symbol") or "").strip().upper()
                try:
                    amt = float(str(r.get("dividend_Rate")).replace("$", "").replace(",", ""))
                except Exception:
                    amt = None
                try:
                    ann = float(str(r.get("indicated_Annual_Dividend")).replace("$", "").replace(",", ""))
                except Exception:
                    ann = None
                if sym and sym not in out:
                    out[sym] = {"date": day.isoformat(), "amount": amt, "annual": ann, "name": r.get("companyName")}
        except Exception as e:
            print("Nasdaq", day, "помилка:", e)
            if i == 0:
                break
        time.sleep(0.25)
    print("Nasdaq календар:", len(out), "тікерів")
    return out


def massive_calendar(days=45):
    """Основне джерело (якщо є ключ MASSIVE_API_KEY): офіційний API дивідендів з оголошеними датами та сумами."""
    key = os.environ.get("MASSIVE_API_KEY", "").strip()
    if not key:
        print("Massive: ключа немає, пропускаю")
        return {}
    today = dt.datetime.now(dt.timezone.utc).date()
    end = today + dt.timedelta(days=days)
    url = ("https://api.massive.com/stocks/v1/dividends?ex_dividend_date.gte=%s&ex_dividend_date.lte=%s"
           "&sort=ex_dividend_date.asc&limit=5000&apiKey=%s" % (today.isoformat(), end.isoformat(), key))
    out = {}
    try:
        for page in range(8):
            d = http(url)
            for r in d.get("results") or []:
                sym = (r.get("ticker") or "").strip().upper()
                exd = r.get("ex_dividend_date")
                if sym and exd and sym not in out:
                    out[sym] = {"date": exd, "amount": r.get("cash_amount"), "annual": None, "name": None,
                                "src": "massive", "pay_date": r.get("pay_date")}
            nxt = d.get("next_url")
            if not nxt:
                break
            url = nxt + ("" if "apiKey=" in nxt else ("&" if "?" in nxt else "?") + "apiKey=" + key)
            time.sleep(13)  # безкоштовний ліміт: 5 запитів на хвилину
    except Exception as e:
        print("Massive ПОМИЛКА:", str(e).replace(key, "***")[:200])
    print("Massive:", len(out), "тікерів")
    return out


def _num(x):
    try:
        return float(str(x).replace("$", "").replace(",", "").strip())
    except Exception:
        return None


def nasdaq_symbol(sym, today):
    """Другий запасний варіант: історія/майбутні виплати конкретного тікера на Nasdaq (акції та ETF)."""
    for cls in ("etf", "stocks"):
        try:
            d = http(f"https://api.nasdaq.com/api/quote/{sym}/dividends?assetclass={cls}")
            rows = ((d.get("data") or {}).get("dividends") or {}).get("rows") or []
            best = None
            for r in rows:
                try:
                    dd = dt.datetime.strptime(r.get("exOrEffDate", ""), "%m/%d/%Y").date()
                except Exception:
                    continue
                if dd >= today and (best is None or dd < best[0]):
                    best = (dd, _num(r.get("amount")))
            time.sleep(0.25)
            if best:
                return {"date": best[0].isoformat(), "amount": best[1], "annual": None, "name": None}
        except Exception:
            time.sleep(0.25)
    return None


def get_price(t, info):
    price = info.get("currentPrice") or info.get("regularMarketPrice") or info.get("navPrice")
    currency = info.get("currency")
    if not price:
        try:
            fi = t.fast_info
            price = fi.get("last_price") or fi.get("lastPrice")
            currency = currency or fi.get("currency")
        except Exception:
            pass
    if not price:
        try:
            h = t.history(period="5d")
            if len(h):
                price = float(h["Close"].iloc[-1])
        except Exception:
            pass
    return price, currency


def hist_dates(t):
    try:
        return sorted(x.date() for x in t.dividends.index)
    except Exception:
        return []


def estimate_from_history(t, today, horizon):
    """Оцінка ex-дати за історією виплат, коли дату ще ніхто не оголосив.
    Щомісячні платники: остання виплата + ~30 днів. Решта (квартал/півроку/рік): та сама дата торік (і за 2-3 роки)."""
    idx = hist_dates(t)
    if len(idx) < 2:
        return None
    if (today - idx[-1]).days > 400:  # понад 13 місяців без виплат — ймовірно, платити припинили
        return None
    end = today + dt.timedelta(days=horizon)
    seq = idx[-7:]
    gaps = sorted((b - a).days for a, b in zip(seq, seq[1:]))
    med = gaps[len(gaps) // 2] if gaps else 999

    def snap(d):
        if d.weekday() == 5: return d - dt.timedelta(days=1)
        if d.weekday() == 6: return d + dt.timedelta(days=1)
        return d

    if 20 <= med <= 45:  # щомісячні
        nxt = idx[-1]
        for _ in range(40):
            nxt += dt.timedelta(days=30)
            if nxt >= today:
                break
        nxt = snap(nxt)
        return nxt if today <= nxt <= end else None

    last, quiet = idx[-1], max(45, int(med * 0.5))   # після свіжої виплати наступну раніше за половину типового інтервалу не чекаємо

    cands = []  # (рік виплати, дата-кандидат): беремо виплати за останні 4 роки і переносимо на цей/наступний рік
    for h in idx:
        if (today - h).days > 4 * 366 or (today - h).days < 300:
            continue
        for yr in (today.year, today.year + 1):
            try:
                c = h.replace(year=yr)
            except ValueError:  # 29 лютого
                c = h.replace(year=yr, day=28)
            if today <= snap(c) <= end and (snap(c) - last).days >= quiet:
                cands.append((h, snap(c)))
    if not cands:
        return None
    return max(cands, key=lambda x: x[0])[1]  # від найсвіжішої підходящої виплати


def yahoo_event(ysym, today, nas=None, trace=None, est_days=None):
    """Джерела по черзі: Yahoo -> календар Nasdaq (день) -> Nasdaq (по тікеру, для ETF) -> оцінка за історією."""
    tr = trace if trace is not None else []
    t = yf.Ticker(ysym)

    # 1) дешева перевірка: чи існує тікер (одна історія цін). Немає ціни — не акція/не існує, далі не тратимо час.
    price, currency = None, None
    for attempt in range(3):  # Yahoo іноді відмовляє через ліміти запитів: пробуємо ще, а не губимо тікер
        try:
            h = t.history(period="5d")
            if len(h):
                price = float(h["Close"].iloc[-1])
                break
        except Exception:
            pass
        time.sleep(1.5 * (attempt + 1))
    tr.append(f"price={price}")
    if not price:
        return None

    # 2) довідкові дані (для ETF Yahoo часто дає 404 "No fundamentals data" — тоді info порожній)
    try:
        info = t.info or {}
    except Exception as e:
        info = {}
        tr.append("yahoo.info: " + str(e)[:50])
    info_failed = not info
    qt = info.get("quoteType")
    if qt and qt not in ("EQUITY", "ETF"):
        tr.append("quoteType=" + str(qt))
        return None
    currency = info.get("currency")

    d, dsrc = None, None
    exd = info.get("exDividendDate")
    if exd:
        d = dt.datetime.fromtimestamp(exd, dt.timezone.utc).date()
        dsrc = "yahoo"
        tr.append(f"yahoo.info date={d}")
    if d and d < today:
        tr.append(f"yahoo date {d} вже минула")
    if nas and nas.get("src") == "massive":
        d, dsrc = dt.date.fromisoformat(nas["date"]), "massive"
        tr.append(f"massive date={d}")
    elif (not d or d < today) and nas:
        d, dsrc = dt.date.fromisoformat(nas["date"]), "nasdaq"
        tr.append(f"nasdaq.calendar date={d}")
    # Nasdaq по тікеру — лише для ETF / коли Yahoo не дав довідку (інакше це сотні зайвих запитів)
    if (not d or d < today) and (info_failed or qt == "ETF") and ysym.isalpha() and len(ysym) <= 5:
        n2 = nasdaq_symbol(ysym, today)
        tr.append(f"nasdaq.symbol={n2}")
        if n2:
            nas = n2
            d, dsrc = dt.date.fromisoformat(n2["date"]), "nasdaq"
    estimated = False
    # Yahoo для ETF інколи віддає довідку без dividendRate (а інколи 404), тому «платить?» перевіряємо кількома ознаками
    pays = (info_failed or qt == "ETF"
            or (info.get("dividendRate") or info.get("trailingAnnualDividendRate") or info.get("dividendYield")
                or info.get("trailingAnnualDividendYield") or info.get("lastDividendValue") or 0) > 0)
    if (not d or d < today) and est_days and pays:
        e = estimate_from_history(t, today, est_days)
        tr.append(f"estimate={e}; історія виплат={[str(x) for x in hist_dates(t)[-4:]]}")
        if e:
            d, estimated, dsrc = e, True, "estimate"
    if not d or d < today:
        return None

    last = info.get("lastDividendValue")
    source = "estimate" if estimated else "last"
    if nas and nas.get("amount") and d.isoformat() == nas["date"] and not estimated:
        last, source = nas["amount"], "declared"
    elif not estimated and dsrc != "massive" and ysym.isalpha() and len(ysym) <= 5:
        # дата підтверджена, а оголошеної суми ще немає: питаємо Nasdaq по тікеру
        n3 = nasdaq_symbol(ysym, today)
        tr.append(f"nasdaq.amount={n3}")
        if n3 and n3.get("amount") and n3["date"] == d.isoformat():
            last, source = n3["amount"], "declared"
    if not last:  # беремо останню виплату з історії (Yahoo іноді відмовляє, тому кілька спроб)
        for attempt in range(3):
            try:
                hist = t.dividends
                last = float(hist.iloc[-1]) if len(hist) else None
                break
            except Exception:
                last = None
                time.sleep(1.5 * (attempt + 1))
    annual = info.get("dividendRate") or info.get("trailingAnnualDividendRate") or (nas or {}).get("annual")
    basis = [x.isoformat() for x in hist_dates(t)[-4:]] if estimated else None
    return {"maybeEtf": bool(qt == "ETF" or info_failed), "estimated": estimated, "basis": basis, "dateSource": dsrc, "date": d.isoformat(), "name": info.get("shortName") or (nas or {}).get("name") or ysym,
            "currency": currency or "USD",
            "amount": last, "amountSource": source, "annual": annual, "price": price,
            "yield": round(last / price * 100, 3) if (last and price) else None,
            "annualYield": round(annual / price * 100, 2) if (annual and price) else None}


def main():
    cfg = json.load(open(P("tickers.json")))
    global BINANCE_PROXY
    BINANCE_PROXY = cfg.get("binance_proxy", BINANCE_PROXY)
    global PROXY_BASE
    PROXY_BASE = BINANCE_PROXY.rsplit("/api/", 1)[0]
    pol = json.load(open(P("exchanges.json")))
    cache_path = P("listings.json")
    cache = json.load(open(cache_path)) if os.path.exists(cache_path) else {}

    listings, stale = {}, []
    skip = set(cfg.get("skip_exchanges", []))
    for name, fn in FETCHERS.items():
        if name in skip:
            print(name, "вимкнено в tickers.json (skip_exchanges)")
            continue
        try:
            listings[name] = fn()
            print(name, "OK", len(listings[name]))
        except Exception as e:
            print(name, "ПОМИЛКА (беру з кешу):", e)
            listings[name] = cache.get(name, {})
            stale.append(name)
    for name, syms in cfg.get("manual_listings", {}).items():
        listings.setdefault(name, {}).update({x.upper(): False for x in syms})
    json.dump({k: v for k, v in listings.items() if k in FETCHERS and k not in skip}, open(cache_path, "w"))

    # універсум: підтверджені акції Binance/Hyperliquid + власний список
    universe = set(cfg.get("extra_symbols", [])) | set(cfg["map"])
    universe |= {s for s, ok in listings.get("Binance", {}).items() if ok}
    universe -= set(cfg.get("blocklist", []))

    today = dt.datetime.now(dt.timezone.utc).date()
    bin_l = listings.get("Binance", {})

    def where_for(sym):
        res = []
        for n, m in listings.items():
            if sym not in m:
                continue
            v = m[sym]
            if n != "Binance" and not (v is True or (v is None and bin_l.get(sym) is True)):
                continue   # крипта з таким самим тікером (LTC, STX…), а не акція
            pays_ = pol["exchanges"].get(n, {}).get("pays", "none")
            if n == "Binance" and sym in set(cfg.get("binance_no_adjust", [])):
                pays_ = "no"   # плечові та крипто-ETF Binance не коригує
            res.append({"name": n, "pays": pays_})
        return res

    try:
        ANN_META.update(json.load(open(P("site", "data.json"))).get("ann_meta", {}))
    except Exception:
        pass
    ann_items, ann_failed = collect_announcements(cfg, today)
    try:
        annotate_meta(ann_items)
        print("Дати з анонсів: опрацьовано", len(ANN_META), "анонсів")
    except Exception as e:
        print("Дати з анонсів ПОМИЛКА:", repr(e)[:120])
    try:
        bdates = bstocks_dates(ann_items, today) if "Binance" not in skip else {}
    except Exception as e:
        print("Binance bStocks ПОМИЛКА:", repr(e)[:120]); bdates = {}
    if FAST:
        if fast_refresh(pol, where_for, ann_items, ann_failed, bdates, stale, today):
            return
        print("Швидкий режим неможливий, роблю повний запуск")
    nas_all = nasdaq_calendar(int(cfg.get("days_ahead", 45)))
    nas_all.update(massive_calendar(int(cfg.get("days_ahead", 45))))  # Massive має пріоритет над Nasdaq
    events, unmapped = [], []
    est_days = int(cfg.get("days_ahead", 45)) if cfg.get("estimate_unconfirmed", True) else None
    deadline = time.time() + int(cfg.get("time_budget_sec", 600))
    dbg = cfg.get("debug_symbols", ["EWY"])
    diag = {}

    def work(sym):
        ysym = cfg["map"].get(sym, sym)
        trace = []
        if time.time() > deadline:
            return sym, ysym, None, ["час вичерпано"]
        try:
            ev = yahoo_event(ysym, today, nas_all.get(ysym.upper()) or nas_all.get(sym), trace, est_days)
        except Exception as e:
            ev = None
            trace.append("ПОМИЛКА " + repr(e)[:80])
        if sym in dbg:
            print("DEBUG", sym, ysym, "|", " ; ".join(trace), "->", ev, flush=True)
            diag[sym] = " ; ".join(trace)
        return sym, ysym, ev, trace

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=int(cfg.get("workers", 5))) as pool:
        results = list(pool.map(work, sorted(universe)))
    skipped = sum(1 for r in results if r[3] == ["час вичерпано"])
    if skipped:
        print("УВАГА: не встигли обробити", skipped, "тікерів (ліміт часу)")
    print("Оброблено тікерів:", len(results))

    # якщо запит до Yahoo/Nasdaq збійнув (а не «дивідендів немає»), лишаємо подію з минулого запуску
    prev = {}
    try:
        for pe in json.load(open(P("site", "data.json"))).get("events", []):
            prev[pe["symbol"]] = pe
    except Exception:
        pass
    kept = []
    for sym, ysym, ev, trace in results:
        failed = any(("ПОМИЛКА" in x) or x == "price=None" or x == "час вичерпано" for x in trace)
        if not ev and failed and sym in prev and prev[sym].get("date", "") >= today.isoformat():
            ev = {k: v for k, v in prev[sym].items() if k not in ("symbol", "yahoo", "exchanges", "announcements")}
            kept.append(sym)
        if ev and ev.get("amount") is None and sym in prev:
            # Yahoo цього разу не дав суму (ліміти запитів): беремо з минулого запуску, щоб % не зникали з календаря
            po = revert_announced({k: v for k, v in prev[sym].items() if k not in ("symbol", "yahoo", "exchanges", "announcements")})
            if po.get("amount") is not None:
                for k in ("amount", "amountSource", "annual", "yield", "annualYield"):
                    ev[k] = po.get(k)
                if ev.get("price") and po.get("amount"):
                    ev["yield"] = round(po["amount"] / ev["price"] * 100, 3)
                print("Суму для", sym, "взято з минулого запуску (Yahoo не відповів)")
        if not ev or (ev["yield"] or 0) < cfg.get("min_yield_percent", 1.0):
            continue
        bd = bdates.get(sym)
        if ev and ev.get("estimated") and bd and bd >= today.isoformat():   # дата з анонсу Binance точніша за оцінку
            ev = {**ev, "date": bd, "estimated": False, "dateSource": "binance"}
        pr = paid_recently(ev, sym, ann_items, today)
        if pr:
            print(f"Пропускаю оцінку {sym} {ev['date']}: виплата вже була {pr} (за анонсом)")
            continue
        ann = match_announcements(sym, ev["date"], ann_items)
        if sym in prev:   # біржа не відповіла цього разу, лишаємо анонси з минулого запуску
            ann += [x for x in prev[sym].get("announcements", []) if x["ex"] in ann_failed and not any(x["ex"] == y["ex"] for y in ann)]
        enrich_amounts(ann, sym, ev["date"], today)
        ev = apply_announced(ev, ann, sym)     # сума з анонсу біржі важливіша за торішню
        events.append({"symbol": sym, "yahoo": ysym, **ev, "exchanges": where_for(sym), "announcements": ann})
    if kept:
        print("Yahoo/Nasdaq збійнули, лишив минулі дані для:", ", ".join(kept))
    # ручні події з tickers.json -> manual_events (коли жодне джерело не знає дату)
    for m in cfg.get("manual_events", []):
        sym = m["symbol"].upper()
        if any(e["symbol"] == sym and e["date"] == m["date"] for e in events):
            continue
        ysym = cfg["map"].get(sym, sym)
        try:
            t = yf.Ticker(ysym)
            try:
                info = t.info or {}
            except Exception:
                info = {}
            price, currency = get_price(t, info)
        except Exception:
            price, currency, info = None, "USD", {}
        amt = m.get("amount")
        where = where_for(sym)
        events.append({"symbol": sym, "yahoo": ysym, "date": m["date"], "name": info.get("shortName") or ysym + " (вручну)",
                       "currency": currency or "USD", "amount": amt, "annual": None, "price": price,
                       "yield": round(amt / price * 100, 3) if (amt and price) else None, "annualYield": None,
                       "exchanges": where, "announcements": match_announcements(sym, m["date"], ann_items), "manual": True})
    # тікери, які схожі на неамериканські (немає даних на Yahoo без мапінгу)
    for sym in sorted(universe):
        if sym not in cfg["map"] and not any(e["symbol"] == sym for e in events):
            unmapped.append(sym)

    events.sort(key=lambda e: (e["date"], e["symbol"]))
    out = {"generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
           "stale_exchanges": stale, "policies": pol, "events": events, "no_dividend_or_unmapped": unmapped,
           "kept_from_previous": kept, "diagnostics": diag, "announcements_failed": ann_failed, "announce_diag": ANN_DIAG,
           "exchange_fields": FIELD_DIAG, "ann_meta": ANN_META}
    save_data(out)
    noamt = [e["symbol"] for e in events if e.get("amount") is None]
    if noamt:
        print(f"УВАГА: {len(noamt)} подій без суми (Yahoo, ймовірно, обмежив запити):", ", ".join(noamt[:15]))
    print("Подій:", len(events), "| суми з анонсів:", ANNOUNCED_LOG or "немає")

FAST = "--fast" in sys.argv or os.environ.get("MODE") == "fast"

if __name__ == "__main__":
    main()
