#!/usr/bin/env python3
"""Збирає дивіденди та біржі -> site/data.json. Запуск: python fetch.py"""
import json, os, time, datetime as dt, urllib.request
import yfinance as yf

ROOT = os.path.dirname(os.path.abspath(__file__))
P = lambda *a: os.path.join(ROOT, *a)
UA = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}


def http(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=UA), timeout=25) as r:
        return json.load(r)


# ---- біржі: повертають {SYMBOL: verified_stock_flag} ----
BINANCE_PROXY = "https://dividend-calendar.ddzisko.workers.dev/api/binance"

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
        print("Binance напряму не вийшло:", e, "-> проксі")
        return http(BINANCE_PROXY)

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

# Variational та LBank: автоматичного підключення поки немає — додавай тікери вручну в tickers.json -> manual_listings
FETCHERS = {"Binance": binance, "GRVT": grvt, "ApeX": apex}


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


def yahoo_event(ysym, today, nas=None):
    t = yf.Ticker(ysym)
    try:  # для ETF Yahoo часто відповідає 404 "No fundamentals data" — тоді працюємо без info
        info = t.info or {}
    except Exception:
        info = {}
    qt = info.get("quoteType")
    if qt and qt not in ("EQUITY", "ETF"):
        return None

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
    if not price:
        return None

    d = None
    exd = info.get("exDividendDate")
    if exd:
        d = dt.datetime.fromtimestamp(exd, dt.timezone.utc).date()
    if not d:
        try:
            v = (t.calendar or {}).get("Ex-Dividend Date")
            if v:
                d = v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v)[:10])
        except Exception:
            pass
    if nas and (not d or d < today):  # Yahoo не дав (або дав стару) дату — беремо з Nasdaq
        d = dt.date.fromisoformat(nas["date"])
    if not d or d < today:
        return None

    last = info.get("lastDividendValue")
    if nas and nas.get("amount") and d.isoformat() == nas["date"]:
        last = nas["amount"]
    if not last:  # беремо останню виплату з історії
        try:
            hist = t.dividends
            last = float(hist.iloc[-1]) if len(hist) else None
        except Exception:
            last = None
    annual = info.get("dividendRate") or info.get("trailingAnnualDividendRate") or (nas or {}).get("annual")
    return {"date": d.isoformat(), "name": info.get("shortName") or (nas or {}).get("name") or ysym,
            "currency": currency or "USD",
            "amount": last, "annual": annual, "price": price,
            "yield": round(last / price * 100, 3) if last else None,
            "annualYield": round(annual / price * 100, 2) if annual else None}


def main():
    cfg = json.load(open(P("tickers.json")))
    pol = json.load(open(P("exchanges.json")))
    cache_path = P("listings.json")
    cache = json.load(open(cache_path)) if os.path.exists(cache_path) else {}

    listings, stale = {}, []
    for name, fn in FETCHERS.items():
        try:
            listings[name] = fn()
            print(name, "OK", len(listings[name]))
        except Exception as e:
            print(name, "ПОМИЛКА (беру з кешу):", e)
            listings[name] = cache.get(name, {})
            stale.append(name)
    for name, syms in cfg.get("manual_listings", {}).items():
        listings.setdefault(name, {}).update({x.upper(): False for x in syms})
    json.dump({k: v for k, v in listings.items() if k in FETCHERS}, open(cache_path, "w"))

    # універсум: підтверджені акції Binance/Hyperliquid + власний список
    universe = set(cfg.get("extra_symbols", [])) | set(cfg["map"])
    universe |= {s for s, ok in listings.get("Binance", {}).items() if ok}
    universe -= set(cfg.get("blocklist", []))

    today = dt.datetime.now(dt.timezone.utc).date()
    nas_all = nasdaq_calendar(int(cfg.get("days_ahead", 45)))
    events, unmapped = [], []
    for sym in sorted(universe):
        ysym = cfg["map"].get(sym, sym)
        try:
            ev = yahoo_event(ysym, today, nas_all.get(ysym.upper()) or nas_all.get(sym))
        except Exception as e:
            ev = None
            if sym in cfg.get("debug_symbols", ["EWY"]):
                print("DEBUG ПОМИЛКА", sym, repr(e))
        time.sleep(0.4)
        if sym in cfg.get("debug_symbols", ["EWY"]):
            print("DEBUG", sym, ysym, "nasdaq:", nas_all.get(ysym.upper()) or nas_all.get(sym), "->", ev)
        if not ev or (ev["yield"] or 0) < cfg.get("min_yield_percent", 1.0):
            continue
        where = [{"name": n, "pays": pol["exchanges"].get(n, {}).get("pays", "unknown")}
                 for n, m in listings.items() if sym in m]
        events.append({"symbol": sym, "yahoo": ysym, **ev, "exchanges": where})
    # тікери, які схожі на неамериканські (немає даних на Yahoo без мапінгу)
    for sym in sorted(universe):
        if sym not in cfg["map"] and not any(e["symbol"] == sym for e in events):
            unmapped.append(sym)

    events.sort(key=lambda e: (e["date"], e["symbol"]))
    out = {"generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
           "stale_exchanges": stale, "policies": pol, "events": events, "no_dividend_or_unmapped": unmapped}
    json.dump(out, open(P("site", "data.json"), "w"), ensure_ascii=False, indent=1)
    print("Подій:", len(events))

if __name__ == "__main__":
    main()
