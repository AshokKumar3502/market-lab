// Hosted copy (GitHub Pages): the pages ask a live server for "/api/...". Answer instead from the JSON files
// hosting/build.py saved, and fetch "/page.html" from this site's own folder (e.g. /market-lab/).
(() => {
  const BASE = new URL(".", document.currentScript.src).pathname;
  const real = window.fetch.bind(window);
  // must match key() in build.py
  const keyOf = (name, p) => {
    const parts = Object.keys(p).sort().filter(k => p[k] !== "" && p[k] != null)
      .map(k => `${k}-${String(p[k]).replace(/[^A-Za-z0-9.-]/g, "_")}`);
    return `api/${name}${parts.length ? "/" + parts.join("__") : ""}.json`;
  };
  const file = async k => {
    const r = await real(BASE + k, {cache: "no-cache"});
    if (!r.ok) throw new Error(k);
    return r.json();
  };
  let TICK = null, TICK_AT = 0;          // every live price, rebuilt with the site: re-read once a minute
  const tick = async () => {
    if (!TICK || Date.now() - TICK_AT > 60000) { TICK = await file("api/tick.json"); TICK_AT = Date.now(); }
    return TICK;
  };

  async function api(name, p) {
    if (name === "sm/live") return file("api/sm/live.json");
    if (name === "research") return file("api/research.json");
    if (name === "tick") {
      const t = await tick(), syms = (p.syms || "").split(",").filter(Boolean);
      return {...t, stocks: Object.fromEntries(syms.map(s => [s, t.stocks[s] || {ltp: null, pct: null}]))};
    }
    if (name === "search") {
      const q = (p.q || "").trim().toUpperCase(), all = await file("api/search.json"), t = await tick();
      return all.filter(x => x.type === "sector" ? x.name.toUpperCase().includes(q) : x.sym.includes(q) || (x.name || "").toUpperCase().includes(q))
        .slice(0, 15).map(x => x.sym ? {...x, pct: (t.stocks[x.sym] || {}).pct} : x);
    }
    if (name === "sm/quote") {
      try { return await file(keyOf(name, p)); }
      catch { const t = await tick(), s = t.stocks[p.sym] || {}; return {sym: p.sym, ltp: s.ltp, time: Date.parse(t.time) / 1000}; }
    }
    if (name === "chart" || name === "sm/chart") {     // intraday charts are built for the indices only
      try { return await file(keyOf(name, p)); } catch { return file(keyOf(name, {...p, tf: "1d"})); }
    }
    if (name === "lab/trades") {                       // built with the default strategy and exit only
      try { return await file(keyOf(name, {sym: p.sym, tf: p.tf})); } catch { return file(keyOf(name, {sym: p.sym})); }
    }
    return file(keyOf(name, p));
  }

  window.fetch = async (input, init) => {
    const url = typeof input === "string" ? input : input.url;
    if (!url.startsWith("/")) return real(input, init);
    const u = new URL(url, location.origin);
    if (!u.pathname.startsWith("/api/")) return real(BASE + u.pathname.slice(1) + u.search, init);
    let body;
    try { body = await api(u.pathname.slice(5), Object.fromEntries(u.searchParams)); }
    catch { body = {error: "Not available on the hosted site."}; }
    return new Response(JSON.stringify(body), {headers: {"Content-Type": "application/json"}});
  };
})();
