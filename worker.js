// Cloudflare Worker для сайту:
//  1) /api/binance — проксі до Binance Futures (GitHub Binance блокує, тому запитуємо звідси);
//     /api/x?u=<https-адреса> — те саме для Bybit, Bitget, OKX та анонсів бірж (білий список хостів);
//  2) закритий доступ за персональними посиланнями + журнал візитів (IP, країна, місто, час);
//  3) /admin — створення та відкликання запрошень, перегляд візитів.
// Закритий доступ вмикається лише коли налаштовані і KV (DB), і секрет ADMIN_KEY.
// Якщо їх немає, сайт відкритий для всіх, як і раніше.

const HOSTS = [
  "https://fapi.binance.com", "https://fapi1.binance.com", "https://fapi2.binance.com",
  "https://fapi3.binance.com", "https://fapi4.binance.com", "https://www.binance.com",
];
const DAY = 86400;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function cookies(request) {
  const out = {};
  for (const part of (request.headers.get("Cookie") || "").split(";")) {
    const i = part.indexOf("=");
    if (i > 0) out[part.slice(0, i).trim()] = part.slice(i + 1).trim();
  }
  return out;
}
function same(a, b) {  // порівняння без витоку за часом
  a = String(a || ""); b = String(b || "");
  let d = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) d |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  return d === 0;
}
const setCookie = (name, value, days) =>
  `${name}=${value}; Path=/; Max-Age=${days * DAY}; HttpOnly; Secure; SameSite=Lax`;
const token = () => [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
const page = (body, status = 200, headers = {}) =>
  new Response(body, { status, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", ...headers } });

const denied = () => page(`<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Доступ за запрошенням</title><body style="font:16px system-ui;max-width:34rem;margin:18vh auto;padding:0 20px;line-height:1.5">
<h1 style="font-size:24px">Доступ за запрошенням</h1><p>Відкрийте персональне посилання, яке вам надіслав власник сайту.</p></body>`, 403);

async function binance(url, request) {
  const tried = {};
  for (const host of HOSTS) {
    try {
      const r = await fetch(host + "/fapi/v1/exchangeInfo", { headers: { "User-Agent": "Mozilla/5.0", Accept: "application/json" } });
      tried[host] = r.status;
      if (!r.ok) continue;
      const d = await r.json();
      if (url.searchParams.has("debug")) {
        const c = {};
        for (const s of d.symbols) {
          const k = `${s.contractType} | ${s.underlyingType} | ${(s.underlyingSubType || []).join(",")}`;
          c[k] = (c[k] || 0) + 1;
        }
        return new Response(JSON.stringify(c, null, 1), { headers: { "content-type": "application/json" } });
      }
      const out = {};
      for (const s of d.symbols) {
        const ct = String(s.contractType || "").toUpperCase();
        if (s.quoteAsset === "USDT" && s.status === "TRADING" && ct.includes("PERPETUAL")) {
          const sub = (s.underlyingSubType || []).map((x) => String(x).toUpperCase());
          out[s.baseAsset] = ct.startsWith("TRADIFI") || sub.includes("TRADFI") || sub.includes("TRADIFI");
        }
      }
      return new Response(JSON.stringify(out), { headers: { "content-type": "application/json", "cache-control": "public, max-age=3600" } });
    } catch (e) { tried[host] = String(e); }
  }
  return new Response(JSON.stringify({ error: "all hosts failed", colo: request.cf && request.cf.colo, tried }),
    { status: 502, headers: { "content-type": "application/json" } });
}


// Загальний проксі лише для публічних даних бірж (GET), із білим списком хостів.
// Потрібен, бо GitHub (США) блокують Binance/Bybit та інші; Cloudflare запитує з Європи.
const PROXY_HOSTS = ["fapi.binance.com", "www.binance.com", "api.bybit.com", "api.bytick.com", "api.bitget.com", "www.okx.com", "www.bitget.com", "announcements.bybit.com", "www.bybit.com"];
async function exchangeProxy(url, request) {
  let target;
  try { target = new URL(url.searchParams.get("u") || ""); } catch (e) { return new Response("bad url", { status: 400 }); }
  if (request.method !== "GET" || target.protocol !== "https:" || !PROXY_HOSTS.includes(target.hostname))
    return new Response("not allowed", { status: 403 });
  try {
    const r = await fetch(target.toString(), { headers: { "User-Agent": "Mozilla/5.0", Accept: "application/json, text/html;q=0.9, */*;q=0.8" } });
    return new Response(await r.text(), { status: r.status, headers: { "content-type": r.headers.get("content-type") || "application/json", "cache-control": "public, max-age=600" } });
  } catch (e) {
    return new Response(JSON.stringify({ error: String(e) }), { status: 502, headers: { "content-type": "application/json" } });
  }
}

async function invite(env, t) {
  if (!t || !/^[0-9a-f]{32}$/.test(t)) return null;
  const inv = await env.DB.get("inv:" + t, "json");
  return inv && !inv.revoked ? inv : null;
}

function logVisit(env, request, who) {
  const cf = request.cf || {};
  const ts = Date.now();
  const key = "log:" + String(9999999999999 - ts).padStart(13, "0") + ":" + token().slice(0, 6);
  const meta = {
    ts, who: String(who).slice(0, 60), ip: request.headers.get("CF-Connecting-IP") || "",
    country: cf.country || "", city: String(cf.city || "").slice(0, 40), org: String(cf.asOrganization || "").slice(0, 50),
    ua: String(request.headers.get("User-Agent") || "").slice(0, 110),
  };
  return env.DB.put(key, "1", { metadata: meta, expirationTtl: 90 * DAY });
}

async function adminPage(env, url) {
  const [inv, logs] = await Promise.all([
    env.DB.list({ prefix: "inv:", limit: 200 }),
    env.DB.list({ prefix: "log:", limit: 300 }),
  ]);
  const origin = url.origin;
  const fresh = url.searchParams.get("new");
  const invRows = inv.keys.map((k) => {
    const m = k.metadata || {}, t = k.name.slice(4);
    return `<tr><td>${esc(m.name)}</td><td>${m.revoked ? "відкликано" : `<input readonly value="${esc(origin + "/?k=" + t)}" onclick="this.select()" size="52">`}</td>
<td>${m.revoked ? "" : `<form method="post" action="/admin/revoke"><input type="hidden" name="t" value="${esc(t)}"><button>Відкликати</button></form>`}</td></tr>`;
  }).join("") || `<tr><td colspan=3>Запрошень ще немає.</td></tr>`;
  const logRows = logs.keys.map((k) => {
    const m = k.metadata || {};
    return `<tr><td><time data-t="${m.ts}"></time></td><td>${esc(m.who)}</td><td><b>${esc(m.ip)}</b></td><td>${esc([m.country, m.city].filter(Boolean).join(", "))}</td><td>${esc(m.org)}</td><td class=ua>${esc(m.ua)}</td></tr>`;
  }).join("") || `<tr><td colspan=6>Візитів ще немає.</td></tr>`;
  return page(`<!doctype html><html lang=uk><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><meta name=robots content=noindex>
<title>Адмінка</title><style>
body{font:15px/1.45 system-ui,sans-serif;margin:0;padding:24px clamp(16px,3vw,48px);color:#15233f;background:#f2f4f8}
h1{margin:0 0 4px}h2{margin:32px 0 10px;font-size:18px}table{border-collapse:collapse;width:100%;background:#fff;border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid #dbe0ea;vertical-align:top}th{color:#5b6678;font-weight:500;font-size:13px}
.ua{color:#5b6678;font-size:12px;max-width:32ch}input,button{font:inherit;padding:7px 10px;border-radius:8px;border:1px solid #c5ccda}button{cursor:pointer;background:#fff}
.new{background:#e1f4ee;padding:10px 14px;border-radius:10px;margin:14px 0}.sm{color:#5b6678;font-size:13px}
</style><h1>Адмінка</h1><div class=sm>Доступ до сайту мають лише ті, хто відкрив своє посилання, і ти.</div>
${fresh ? `<div class=new>Посилання створено. Надішли його другу: <br><input readonly value="${esc(origin + "/?k=" + fresh)}" onclick="this.select()" size="60"></div>` : ""}
<h2>Запрошення</h2>
<form method=post action=/admin/invite><input name=name placeholder="Ім'я друга" required maxlength=40> <button>Створити посилання</button></form><br>
<table><tr><th>Кому</th><th>Посилання</th><th></th></tr>${invRows}</table>
<h2>Останні візити</h2><div class=sm>Час показано в твоєму часовому поясі. Журнал зберігається 90 днів. Попередь друзів, що IP-адреса фіксується.</div><br>
<table><tr><th>Коли</th><th>Хто</th><th>IP</th><th>Місце</th><th>Провайдер</th><th>Браузер</th></tr>${logRows}</table>
<script>document.querySelectorAll("time[data-t]").forEach(e=>e.textContent=new Date(+e.dataset.t).toLocaleString("uk-UA"))</script></html>`);
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url), p = url.pathname;
    if (p === "/api/binance") return binance(url, request);
    if (p === "/api/x") return exchangeProxy(url, request);
    if (!(env.DB && env.ADMIN_KEY)) return env.ASSETS.fetch(request);  // закритий доступ ще не налаштований

    const ck = cookies(request);
    const isAdmin = same(ck.dca, env.ADMIN_KEY);

    if (p === "/admin") {
      const key = url.searchParams.get("key");
      if (key && same(key, env.ADMIN_KEY))
        return new Response(null, { status: 302, headers: { Location: "/admin", "Set-Cookie": setCookie("dca", key, 30), "cache-control": "no-store" } });
      if (!isAdmin) return new Response("Not found", { status: 404 });
      return adminPage(env, url);
    }
    if (p.startsWith("/admin/")) {
      if (!isAdmin || request.method !== "POST") return new Response("Not found", { status: 404 });
      if (request.headers.get("Origin") && new URL(request.headers.get("Origin")).origin !== url.origin)
        return new Response("Forbidden", { status: 403 });
      const f = await request.formData();
      if (p === "/admin/invite") {
        const name = String(f.get("name") || "").trim().slice(0, 40);
        if (!name) return new Response(null, { status: 303, headers: { Location: "/admin" } });
        const t = token(), meta = { name, created: Date.now() };
        await env.DB.put("inv:" + t, JSON.stringify(meta), { metadata: meta });
        return new Response(null, { status: 303, headers: { Location: "/admin?new=" + t } });
      }
      if (p === "/admin/revoke") {
        const t = String(f.get("t") || ""), cur = await invite(env, t);
        if (cur) { const meta = { ...cur, revoked: true }; await env.DB.put("inv:" + t, JSON.stringify(meta), { metadata: meta }); }
        return new Response(null, { status: 303, headers: { Location: "/admin" } });
      }
      return new Response("Not found", { status: 404 });
    }

    // вхід за персональним посиланням: /?k=...
    const k = url.searchParams.get("k");
    if (k) {
      if (!(await invite(env, k))) return denied();
      url.searchParams.delete("k");
      return new Response(null, { status: 302, headers: { Location: url.pathname + (url.search || ""), "Set-Cookie": setCookie("dc", k, 365), "cache-control": "no-store" } });
    }

    let who = isAdmin ? "адмін" : null;
    if (!who) { const inv = await invite(env, ck.dc); if (inv) who = inv.name; }
    if (!who) return denied();
    if (!isAdmin && (p === "/" || p === "/index.html")) ctx.waitUntil(logVisit(env, request, who));
    return env.ASSETS.fetch(request);
  },
};
