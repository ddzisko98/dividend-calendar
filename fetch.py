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
def binance():
    d = http("https://fapi.binance.com/fapi/v1/exchangeInfo")
    return {s["baseAsset"]: "TRADFI" in [x.upper() for x in s.get("underlyingSubType", [])]
            for s in d["symbols"] if s.get("quoteAsset") == "USDT" and s.get("status") == "TRADING"
            and s.get("contractType") == "PERPETUAL"}

def bybit():
    d = http("https://api.bybit.com/v5/market/tickers?category=linear")
    return {t["symbol"][:-4]: False for t in d["result"]["list"] if t["symbol"].endswith("USDT")}

def okx():
    d = http("https://www.okx.com/api/v5/market/tickers?instType=SWAP")
    return {t["instId"].split("-")[0]: False for t in d["data"] if t["instId"].endswith("-USDT-SWAP")}

def hyperliquid():  # HIP-3 ринки мають вигляд "dex:TICKER"
    out = {}
    for m in http("https://api.hyperliquid.xyz/info", {"type": "allPerpMetas"}):
        for u in m.get("universe", []):
            if ":" in u["name"]:
                out[u["name"].split(":")[1].upper()] = True
    return out

FETCHERS = {"Binance": binance, "Bybit": bybit, "OKX": okx, "Hyperliquid": hyperliquid}


def yahoo_event(ysym, today):
    info = yf.Ticker(ysym).info
    if info.get("quoteType") not in ("EQUITY", "ETF"):
        return None
    price = info.get("currentPrice") or info.get("regularMarketPrice")
    exd = info.get("exDividendDate")
    if not price or not exd:
        return None
    d = dt.datetime.fromtimestamp(exd, dt.timezone.utc).date()
    if d < today:
        return None
    last, annual = info.get("lastDividendValue"), info.get("dividendRate")
    return {"date": d.isoformat(), "name": info.get("shortName"), "currency": info.get("currency"),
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
    json.dump(listings, open(cache_path, "w"))

    # універсум: підтверджені акції Binance/Hyperliquid + власний список
    universe = set(cfg.get("extra_symbols", [])) | set(cfg["map"])
    for n in ("Binance", "Hyperliquid"):
        universe |= {s for s, ok in listings.get(n, {}).items() if ok}

    today = dt.datetime.now(dt.timezone.utc).date()
    events, unmapped = [], []
    for sym in sorted(universe):
        ysym = cfg["map"].get(sym, sym)
        try:
            ev = yahoo_event(ysym, today)
        except Exception as e:
            ev = None
        time.sleep(0.4)
        if not ev:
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
