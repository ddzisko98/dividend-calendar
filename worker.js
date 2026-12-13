// Проксі до Binance Futures: GitHub (США) Binance блокує, тому запитуємо з Cloudflare.
// Віддає {ТІКЕР: true/false}, де true = акція/TradFi-контракт.
const HOSTS = [
  "https://fapi.binance.com",
  "https://fapi1.binance.com",
  "https://fapi2.binance.com",
  "https://fapi3.binance.com",
  "https://fapi4.binance.com",
  "https://www.binance.com",
];

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== "/api/binance") return env.ASSETS.fetch(request);

    const tried = {};
    for (const host of HOSTS) {
      try {
        const r = await fetch(host + "/fapi/v1/exchangeInfo", {
          headers: { "User-Agent": "Mozilla/5.0", Accept: "application/json" },
        });
        tried[host] = r.status;
        if (!r.ok) continue;
        const d = await r.json();
        const out = {};
        for (const s of d.symbols) {
          if (s.quoteAsset === "USDT" && s.status === "TRADING" && s.contractType === "PERPETUAL") {
            out[s.baseAsset] = (s.underlyingSubType || []).some((x) => String(x).toUpperCase() === "TRADFI");
          }
        }
        return new Response(JSON.stringify(out), {
          headers: { "content-type": "application/json", "cache-control": "public, max-age=3600" },
        });
      } catch (e) {
        tried[host] = String(e);
      }
    }
    return new Response(JSON.stringify({ error: "all hosts failed", colo: request.cf && request.cf.colo, tried }), {
      status: 502,
      headers: { "content-type": "application/json" },
    });
  },
};
