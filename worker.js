// Невеликий проксі: Cloudflare запитує Binance з Європи (GitHub з США Binance блокує).
// Віддає лише список {ТІКЕР: true/false}, де true = акція/TradFi-контракт.
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/api/binance") {
      const r = await fetch("https://fapi.binance.com/fapi/v1/exchangeInfo", {
        headers: { "User-Agent": "Mozilla/5.0" },
      });
      if (!r.ok) {
        return new Response(JSON.stringify({ error: r.status }), {
          status: 502,
          headers: { "content-type": "application/json" },
        });
      }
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
    }
    return env.ASSETS.fetch(request);
  },
};
