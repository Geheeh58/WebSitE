"""/market research: S&P 500 and ETF snapshot, news, macro and an AI-written brief.

Data (free, unofficial, no key): Yahoo Finance chart + quoteSummary (fund profile,
top holdings, sector weights), Yahoo Finance RSS headlines, Forex Factory weekly
calendar (FOMC, CPI, jobs). AI brief (extended depth): Anthropic Messages API with
the server-side web search tool, key from ANTHROPIC_API_KEY.

Run:  python3 gold/market.py SPY              # print the quick data snapshot
      python3 gold/market.py overview
      python3 gold/market.py QQQ --extended   # also calls Claude (needs ANTHROPIC_API_KEY)

Nothing here places an order. The brief is analysis, not advice.
"""
import datetime as dt
import http.cookiejar
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
UTC = dt.timezone.utc
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36"}
SOURCE = "Yahoo Finance · Forex Factory calendar"
DISCLAIMER = "For informational purposes only. Not financial advice."

BROAD = ["SPY", "QQQ", "DIA", "IWM", "VTI"]
SECTORS = {"XLK": "Technology", "XLF": "Financials", "XLE": "Energy", "XLV": "Health Care",
           "XLY": "Cons. Discretionary", "XLP": "Cons. Staples", "XLI": "Industrials", "XLU": "Utilities",
           "XLB": "Materials", "XLRE": "Real Estate", "XLC": "Communication"}
CACHE_SECONDS = 300
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")

TICKER_RE = re.compile(r"^\^?[A-Z0-9][A-Z0-9.\-=]{0,9}$")


class InvalidTicker(Exception):
    pass


# ---------------------------------------------------------------- Yahoo session (cookie + crumb)

_sess = {"opener": None, "crumb": None, "t": 0.0}
_sess_lock = threading.Lock()


def _session(refresh=False):
    with _sess_lock:
        if refresh or not _sess["crumb"] or time.time() - _sess["t"] > 3600:
            cj = http.cookiejar.CookieJar()
            op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
            try:
                op.open(urllib.request.Request("https://fc.yahoo.com", headers=UA), timeout=15)
            except Exception:
                pass  # the 404 still sets the session cookie
            crumb = op.open(urllib.request.Request("https://query1.finance.yahoo.com/v1/test/getcrumb", headers=UA),
                            timeout=15).read().decode().strip()
            _sess.update(opener=op, crumb=crumb, t=time.time())
        return _sess["opener"], _sess["crumb"]


def _get_json(url, crumb=False, timeout=20):
    for attempt in range(2):
        op, cr = _session(refresh=attempt == 1) if crumb else (urllib.request.build_opener(), None)
        u = url + (("&" if "?" in url else "?") + "crumb=" + urllib.parse.quote(cr) if cr else "")
        try:
            with op.open(urllib.request.Request(u, headers=UA), timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise InvalidTicker("not found")
            if e.code in (401, 403) and crumb and attempt == 0:
                continue  # stale crumb: refresh once
            if e.code == 429 and attempt == 0:
                time.sleep(2)
                url = url.replace("query2", "query1")
                continue
            raise


def _get_raw(url, timeout=20):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def daily_bars(ticker, rng="2y"):
    d = _get_json("https://query2.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=1d"
                  % (urllib.parse.quote(ticker), rng))
    res = (d.get("chart") or {}).get("result")
    if not res:
        raise InvalidTicker("no price data")
    r = res[0]
    q = r["indicators"]["quote"][0]
    out = []
    for i, t in enumerate(r.get("timestamp") or []):
        c = q["close"][i]
        if c is None:
            continue
        out.append({"t": dt.datetime.fromtimestamp(t, UTC), "c": c, "h": q["high"][i] or c, "l": q["low"][i] or c,
                    "v": (q.get("volume") or [0])[i] or 0})
    if len(out) < 2:
        raise InvalidTicker("not enough price history")
    return out, r["meta"]


def summary(ticker):
    d = _get_json("https://query2.finance.yahoo.com/v10/finance/quoteSummary/%s?modules=price,summaryDetail,"
                  "fundProfile,topHoldings,defaultKeyStatistics" % urllib.parse.quote(ticker), crumb=True)
    res = (d.get("quoteSummary") or {}).get("result")
    if not res:
        raise InvalidTicker("no quote data")
    return res[0]


def _raw(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d.get("raw") if isinstance(d, dict) else d


# ---------------------------------------------------------------- indicators

def sma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def rsi(closes, n=14):
    if len(closes) <= n:
        return None
    g = l = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        g += max(d, 0)
        l += max(-d, 0)
    ag, al = g / n, l / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def _ret_since(bars, days):
    """Return from the close nearest `days` calendar days ago to the last close."""
    target = bars[-1]["t"] - dt.timedelta(days=days)
    base = next((b for b in reversed(bars) if b["t"] <= target), None)
    return (bars[-1]["c"] / base["c"] - 1) * 100 if base else None


def _prev_close(bars, meta):
    """Previous session's close: the second-to-last daily bar if the last bar is today's
    (or the latest) session, otherwise the last bar."""
    mt = meta.get("regularMarketTime")
    if mt and bars[-1]["t"].astimezone(NY).date() < dt.datetime.fromtimestamp(mt, UTC).astimezone(NY).date():
        return bars[-1]["c"]
    return bars[-2]["c"]


def _state_from_meta(meta):
    """REGULAR / PRE / POST / CLOSED from the chart's trading periods."""
    p = meta.get("currentTradingPeriod") or {}
    now = time.time()
    for name, key in (("PRE", "pre"), ("REGULAR", "regular"), ("POST", "post")):
        per = p.get(key) or {}
        if per.get("start", 0) <= now < per.get("end", 0):
            return name
    return "CLOSED"


def _ytd(bars):
    y = bars[-1]["t"].astimezone(NY).year
    prev = [b for b in bars if b["t"].astimezone(NY).year < y]
    return (bars[-1]["c"] / prev[-1]["c"] - 1) * 100 if prev else None


# ---------------------------------------------------------------- research

def validate(ticker):
    t = (ticker or "").strip().upper()
    if not TICKER_RE.match(t):
        raise InvalidTicker("“%s” isn't a valid ticker format (e.g. SPY, QQQ, ^GSPC)" % ticker)
    return t


def ticker_data(ticker):
    t = validate(ticker)
    bars, meta = daily_bars(t)
    qs, fund_note = {}, None
    for attempt in range(2):  # fund details are optional; price data is not
        try:
            qs = summary(t)
            break
        except InvalidTicker:
            break
        except Exception as e:
            fund_note = "Fund details unavailable (%s)." % type(e).__name__
            time.sleep(1)
    if qs:
        fund_note = None
    closes = [b["c"] for b in bars]
    pr = qs.get("price", {})
    sd = qs.get("summaryDetail", {})
    price = _raw(pr, "regularMarketPrice") or meta.get("regularMarketPrice") or closes[-1]
    prev = _raw(pr, "regularMarketPreviousClose") or _prev_close(bars, meta)
    last_year = [b for b in bars if b["t"] >= bars[-1]["t"] - dt.timedelta(days=365)]
    ma50, ma200 = sma(closes, 50), sma(closes, 200)
    vol = _raw(pr, "regularMarketVolume") or bars[-1]["v"]
    avg_vol = _raw(sd, "averageVolume") or (sum(b["v"] for b in bars[-50:]) / min(50, len(bars)))
    state = (pr.get("marketState") or "").upper() or _state_from_meta(meta)
    mtime = _raw(pr, "regularMarketTime") or meta.get("regularMarketTime")
    fp = qs.get("fundProfile", {})
    th = qs.get("topHoldings", {})
    d = {
        "fund_note": fund_note,
        "ticker": t, "name": pr.get("longName") or pr.get("shortName") or meta.get("longName") or t,
        "type": pr.get("quoteType") or meta.get("instrumentType") or "", "currency": pr.get("currency") or meta.get("currency") or "USD",
        "price": price, "prev": prev, "chg": price - prev, "chg_pct": (price / prev - 1) * 100,
        "hi52": max(b["h"] for b in last_year), "lo52": min(b["l"] for b in last_year),
        "ytd": _ytd(bars), "r1m": _ret_since(bars, 30), "r3m": _ret_since(bars, 91), "r1y": _ret_since(bars, 365),
        "vol": vol, "avg_vol": avg_vol, "ma50": ma50, "ma200": ma200, "rsi": rsi(closes),
        "market_state": state, "market_time": dt.datetime.fromtimestamp(mtime, UTC) if mtime else bars[-1]["t"],
        "expense_ratio": _raw(fp, "feesExpensesInvestment", "annualReportExpenseRatio"),
        "aum": _raw(sd, "totalAssets") or _raw(qs.get("defaultKeyStatistics", {}), "totalAssets"),
        "holdings": [(h.get("symbol") or "", h.get("holdingName") or "", _raw(h, "holdingPercent"))
                     for h in th.get("holdings", [])[:10]],
        "sectors": sorted([(k, _raw(v)) for s in th.get("sectorWeightings", []) for k, v in s.items() if _raw(v)],
                          key=lambda x: -x[1]),
    }
    return d


def overview_data():
    rows = []
    for t in BROAD + list(SECTORS):
        try:
            bars, meta = daily_bars(t, "1y")
        except Exception:
            rows.append({"ticker": t, "error": True})
            continue
        closes = [b["c"] for b in bars]
        price = meta.get("regularMarketPrice") or closes[-1]
        prev = _prev_close(bars, meta)
        rows.append({"ticker": t, "name": SECTORS.get(t, ""), "price": price, "chg_pct": (price / prev - 1) * 100,
                     "r1m": _ret_since(bars, 30), "r3m": _ret_since(bars, 91), "ytd": _ytd(bars),
                     "ma50": sma(closes, 50), "ma200": sma(closes, 200), "rsi": rsi(closes)})
        time.sleep(0.2)
    spy = next((r for r in rows if r["ticker"] == "SPY" and not r.get("error")), None)
    for r in rows:
        if spy and not r.get("error"):
            r["rs1m"] = (r["r1m"] or 0) - (spy["r1m"] or 0)
            r["rs1d"] = r["chg_pct"] - spy["chg_pct"]
    state = ""
    try:
        state = (summary("SPY").get("price", {}).get("marketState") or "").upper()
    except Exception:
        try:
            state = _state_from_meta(daily_bars("SPY", "5d")[1])
        except Exception:
            pass
    return {"rows": rows, "spy": spy, "market_state": state}


def macro():
    out = {}
    for name, sym in (("VIX", "^VIX"), ("US10Y", "^TNX")):
        try:
            bars, meta = daily_bars(sym, "1mo")
            last = meta.get("regularMarketPrice") or bars[-1]["c"]
            prev = bars[-2]["c"] if len(bars) > 1 else last
            out[name] = (last, last - prev)
        except Exception:
            out[name] = None
    out["events"] = calendar_week()
    return out


def calendar_week():
    """USD high-impact events this week (FOMC, CPI, jobs, GDP, PCE...). None if unavailable."""
    try:
        ev = json.loads(_get_raw("https://nfs.faireconomy.media/ff_calendar_thisweek.json"))
    except Exception:
        return None
    now = dt.datetime.now(UTC)
    out = []
    for e in ev:
        if e.get("country") != "USD" or e.get("impact") != "High":
            continue
        try:
            when = dt.datetime.fromisoformat(e["date"]).astimezone(UTC)
        except Exception:
            continue
        if when >= now - dt.timedelta(hours=12):
            out.append((when, e.get("title", ""), e.get("forecast") or "", e.get("previous") or ""))
    return sorted(out)[:8]


def headlines(tickers, hours=72, limit=8):
    """Yahoo Finance RSS headlines for the tickers, newest first. Empty list on failure."""
    now = dt.datetime.now(UTC)
    seen, out = set(), []
    for t in tickers:
        try:
            root = ET.fromstring(_get_raw("https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=US&lang=en-US"
                                          % urllib.parse.quote(t)))
        except Exception:
            continue
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            if not title or title in seen:
                continue
            try:
                when = dt.datetime.strptime((it.findtext("pubDate") or "")[:25], "%a, %d %b %Y %H:%M:%S").replace(tzinfo=UTC)
            except Exception:
                when = None
            if when and now - when > dt.timedelta(hours=hours):
                continue
            seen.add(title)
            out.append({"when": when, "title": title, "link": (it.findtext("link") or "").split("?")[0], "for": t})
    out.sort(key=lambda x: x["when"] or now, reverse=True)
    return out[:limit]


# ---------------------------------------------------------------- cache

_cache = {}
_cache_lock = threading.Lock()


def _cached(key, fn):
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1], True
    val = fn()
    with _cache_lock:
        _cache[key] = (time.time(), val)
    return val, False


def research(query, depth="extended"):
    """Gather everything for /market. Returns a dict; raises InvalidTicker for bad input."""
    q = (query or "").strip()
    mode = "overview" if q.lower() == "overview" else "ticker"
    key = "overview" if mode == "overview" else validate(q)
    data, hit = _cached(("data", key), overview_data if mode == "overview" else (lambda: ticker_data(key)))
    out = {"mode": mode, "key": key, "data": data, "cached": hit, "fetched": dt.datetime.now(UTC),
           "depth": depth, "notes": []}
    if depth == "extended":
        try:
            out["macro"], _ = _cached(("macro",), macro)
        except Exception as e:
            out["macro"] = None
            out["notes"].append("Macro data unavailable (%s)." % type(e).__name__)
        try:
            tick = ["^GSPC"] if mode == "overview" else [key, "^GSPC"]
            out["news"], _ = _cached(("news", key), lambda: headlines(tick))
            if not out["news"]:
                out["notes"].append("No headlines found in the last 72h.")
        except Exception as e:
            out["news"] = []
            out["notes"].append("News unavailable (%s)." % type(e).__name__)
    return out


# ---------------------------------------------------------------- AI brief (Claude)

SYSTEM_PROMPT = """You are a markets research analyst writing a short brief for a Discord channel about US index ETFs.

Write only from the data block and from news you find with the web_search tool (use it for fresh market news, this week's major earnings and macro events; prefer Reuters, CNBC, Bloomberg, Yahoo Finance, AP, WSJ). Never invent prices, figures, causes or events. If a cause isn't supported by a headline or the data, say the move has no clear catalyst. When you cite news, name the outlet in brackets, e.g. [Reuters].

You give analysis, not advice: never tell the reader to buy, sell, hold, enter or exit, never give price targets as recommendations, and never tailor anything to a person's situation.

Format (Discord markdown, no tables, no preamble, at most about 2,800 characters in total). Use exactly these bold headings, in this order:
**What's driving it** (2-4 bullets tying the price action to specific news or data)
**Trend & momentum** (moving averages, RSI, returns; what they say, plainly)
**Sector rotation** (overview mode only: leaders and laggards vs SPY and what that says about risk appetite; omit this heading for a single ticker)
**Risks & catalysts** (upcoming events with dates when known; key risks)
**Bull case / bear case** (one or two lines each, both conditional, e.g. "if X, then Y")"""


def _data_block(r):
    """Compact JSON of the gathered data for the model."""
    def rnd(v, n=2):
        return round(v, n) if isinstance(v, (int, float)) else v
    if r["mode"] == "overview":
        rows = [{k: rnd(v) for k, v in row.items()} for row in r["data"]["rows"] if not row.get("error")]
        payload = {"mode": "overview", "market_state": r["data"]["market_state"], "etfs": rows}
    else:
        d = r["data"]
        payload = {k: rnd(v) for k, v in d.items() if k not in ("holdings", "sectors", "market_time")}
        payload["market_time_utc"] = d["market_time"].isoformat()
        payload["top_holdings"] = [(s, rnd((p or 0) * 100)) for s, n, p in d["holdings"]]
        payload["sector_weights_pct"] = [(s, rnd(w * 100)) for s, w in d["sectors"][:6]]
    m = r.get("macro") or {}
    payload["macro"] = {"VIX": m.get("VIX"), "US10Y_pct": m.get("US10Y"),
                        "usd_high_impact_events_utc": [(w.isoformat(), t, f, p) for w, t, f, p in (m.get("events") or [])]}
    payload["headlines"] = [{"utc": h["when"].isoformat() if h["when"] else None, "title": h["title"], "ticker": h["for"]}
                            for h in r.get("news") or []]
    payload["generated_utc"] = r["fetched"].isoformat()
    return json.dumps(payload, default=str)


def ai_brief(r, client=None, max_continuations=3):
    """Ask Claude for the brief. Returns (text, model_used). Raises on API errors."""
    import anthropic  # imported here so quick mode works without the package

    client = client or anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    what = "the US market overview (broad ETFs + 11 sector ETFs)" if r["mode"] == "overview" else r["key"]
    messages = [{"role": "user", "content": "Write the brief for %s.\n\nData (JSON):\n%s" % (what, _data_block(r))}]
    for _ in range(max_continuations + 1):
        resp = client.beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium"},
            system=SYSTEM_PROMPT,
            tools=[{"type": "web_search_20260209", "name": "web_search", "max_uses": 4}],
            messages=messages,
        )
        if resp.stop_reason == "pause_turn":  # server-side search loop paused: resend to resume
            messages = messages[:1] + [{"role": "assistant", "content": resp.content}]
            continue
        break
    if resp.stop_reason == "refusal":
        cat = getattr(getattr(resp, "stop_details", None), "category", None)
        raise RuntimeError("the model declined to write this brief%s" % (" (%s)" % cat if cat else ""))
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    if not text:
        raise RuntimeError("the model returned no text (stop reason: %s)" % resp.stop_reason)
    return text, resp.model


# ---------------------------------------------------------------- rules-based brief (free, no AI)

DEFENSIVE = ("XLP", "XLU", "XLV", "XLRE")
CYCLICAL = ("XLK", "XLY", "XLF", "XLI", "XLB", "XLE", "XLC")


def _p2(v):
    return "%.2f" % v


def _trend_lines(name, price, ma50, ma200, rsi14, r1m, r3m, hi52=None):
    out = []
    if ma50 and ma200:
        pos = ("above both" if price >= ma50 and price >= ma200 else "below both" if price < ma50 and price < ma200
               else "between")
        out.append("• Price %s is **%s** the 50-day (%s) and 200-day (%s) averages." % (_p2(price), pos, _p2(ma50), _p2(ma200)))
        out.append("• The 50-day is %s the 200-day: the longer-term trend structure is **%s**." % (
            "above" if ma50 >= ma200 else "below", "up" if ma50 >= ma200 else "down"))
    elif ma50:
        out.append("• Price is %s the 50-day average (%s); not enough history for the 200-day." % ("above" if price >= ma50 else "below", _p2(ma50)))
    if rsi14 is not None:
        zone = "overbought (≥70)" if rsi14 >= 70 else "oversold (≤30)" if rsi14 <= 30 else "weak side of neutral" if rsi14 < 45 else "strong side of neutral" if rsi14 > 55 else "neutral"
        out.append("• RSI(14) %.0f: %s." % (rsi14, zone))
    if r1m is not None and r3m is not None:
        out.append("• Momentum: %+.1f%% over 1 month, %+.1f%% over 3 months (%s)." % (
            r1m, r3m, "both rising" if r1m > 0 and r3m > 0 else "both falling" if r1m < 0 and r3m < 0 else "mixed"))
    if hi52:
        out.append("• %.1f%% below its 52-week high (%s)." % ((1 - price / hi52) * 100, _p2(hi52)))
    return out


def _risk_lines(r, extra=()):
    out = list(extra)
    m = r.get("macro") or {}
    if m.get("VIX"):
        v, ch = m["VIX"]
        out.append("• VIX %.1f (%+.1f): %s." % (v, ch, "calm conditions" if v < 16 else "elevated, expect bigger daily swings" if v < 25 else "stressed market, wide swings likely"))
    if m.get("US10Y"):
        y, ch = m["US10Y"]
        if abs(ch) >= 0.05:
            out.append("• US 10-year yield %s %.2f pts to %.2f%%: a big yield move can pressure rate-sensitive and growth stocks." % ("up" if ch > 0 else "down", abs(ch), y))
    ev = m.get("events")
    if ev:
        out.append("• This week (USD high-impact): " + "; ".join("%s <t:%d:f>" % (t, int(w.timestamp())) for w, t, f, p in ev[:4]) + ".")
    elif ev == []:
        out.append("• No USD high-impact data left this week.")
    return out or ["• No macro data available."]


def _cases(name, price, ma50, ma200, hi52=None, lo52=None):
    """Conditional bull/bear lines from where price sits relative to its 50/200-day averages."""
    lo, hi = sorted([ma50, ma200])
    nxt_hi = (" Next reference: the 52-week high %s." % _p2(hi52)) if hi52 else ""
    nxt_lo = (" Next reference: the 52-week low %s." % _p2(lo52)) if lo52 else ""
    if price < lo:
        return ["• Bull: if %s reclaims %s and then %s, the trend structure turns back up." % (name, _p2(lo), _p2(hi)),
                "• Bear: if it keeps closing below %s, the downtrend extends.%s" % (_p2(lo), nxt_lo)]
    if price < hi:
        return ["• Bull: if %s holds %s and climbs back over %s, the uptrend structure is restored." % (name, _p2(lo), _p2(hi)),
                "• Bear: if it closes below %s, the trend weakens further.%s" % (_p2(lo), nxt_lo)]
    return ["• Bull: if %s stays above %s, the uptrend remains intact.%s" % (name, _p2(hi), nxt_hi),
            "• Bear: if it closes back below %s, momentum fades; below %s the trend breaks." % (_p2(hi), _p2(lo))]


def rules_brief(r):
    """A factual read of the gathered data with fixed rules. No AI, no invented causes."""
    news = r.get("news") or []
    L = []
    if r["mode"] == "overview":
        rows = [x for x in r["data"]["rows"] if not x.get("error")]
        spy = r["data"]["spy"]
        sect = sorted([x for x in rows if x["ticker"] in SECTORS], key=lambda x: -(x.get("rs1m") or -999))
        L.append("**What's moving**")
        if spy:
            up = sum(1 for x in sect if x["chg_pct"] > 0)
            L.append("• SPY %+.2f%% today; %d of %d sectors up." % (spy["chg_pct"], up, len(sect)))
            day = sorted(sect, key=lambda x: -x["chg_pct"])
            if day:
                L.append("• Best today: %s %+.2f%% · worst: %s %+.2f%%." % (day[0]["ticker"], day[0]["chg_pct"], day[-1]["ticker"], day[-1]["chg_pct"]))
        for h in news[:3]:
            L.append("• Headline: %s" % h["title"])
        if news:
            L.append("_Headlines are context, not confirmed causes._")
        L.append("\n**Trend & momentum (SPY)**")
        if spy:
            L += _trend_lines("SPY", spy["price"], spy["ma50"], spy["ma200"], spy["rsi"], spy["r1m"], spy["r3m"])
        L.append("\n**Sector rotation**")
        if sect:
            L.append("• 1M leaders vs SPY: " + ", ".join("%s %s (%+.1f)" % (x["ticker"], SECTORS[x["ticker"]], x["rs1m"]) for x in sect[:3]) + ".")
            L.append("• 1M laggards vs SPY: " + ", ".join("%s %s (%+.1f)" % (x["ticker"], SECTORS[x["ticker"]], x["rs1m"]) for x in sect[-3:][::-1]) + ".")
            d = [x["rs1m"] for x in sect if x["ticker"] in DEFENSIVE]
            c = [x["rs1m"] for x in sect if x["ticker"] in CYCLICAL]
            if d and c:
                gap = sum(d) / len(d) - sum(c) / len(c)
                L.append("• Defensive sectors are %s cyclicals by %.1f pts over 1 month: %s." % (
                    "beating" if gap > 0 else "trailing", abs(gap),
                    "a risk-off tone (money favouring safety)" if gap > 1 else "a risk-on tone (money favouring growth)" if gap < -1 else "no strong rotation signal"))
            above200 = sum(1 for x in sect if x["ma200"] and x["price"] >= x["ma200"])
            L.append("• Breadth: %d/11 sectors above their 200-day average." % above200)
        L.append("\n**Risks & catalysts**")
        L += _risk_lines(r)
        if spy and spy["ma50"] and spy["ma200"]:
            L.append("\n**Bull case / bear case**")
            L += _cases("SPY", spy["price"], spy["ma50"], spy["ma200"])
    else:
        d = r["data"]
        L.append("**What's moving**")
        vr = (d["vol"] / d["avg_vol"]) if d["avg_vol"] else None
        L.append("• %s %+.2f%% (%+.2f)%s." % (d["ticker"], d["chg_pct"], d["chg"],
                                              (" on %.2f× average volume (%s)" % (vr, "heavy, a more convincing move" if vr >= 1.3 else "light, a less convincing move" if vr <= 0.7 else "normal")) if vr else ""))
        for h in news[:3]:
            L.append("• Headline: %s" % h["title"])
        if news:
            L.append("_Headlines are context, not confirmed causes._")
        L.append("\n**Trend & momentum**")
        L += _trend_lines(d["ticker"], d["price"], d["ma50"], d["ma200"], d["rsi"], d["r1m"], d["r3m"], d["hi52"])
        extra = []
        if d["holdings"]:
            top = sum((p or 0) for s, n, p in d["holdings"]) * 100
            if top:
                extra.append("• Concentration: the top 10 holdings are %.0f%% of the fund%s." % (top, ", so a few stocks drive it" if top >= 40 else ""))
        if d["sectors"] and d["sectors"][0][1] >= 0.3:
            extra.append("• Sector tilt: %.0f%% %s." % (d["sectors"][0][1] * 100, d["sectors"][0][0].replace("_", " ")))
        L.append("\n**Risks & catalysts**")
        L += _risk_lines(r, extra)
        if d["ma50"] and d["ma200"]:
            L.append("\n**Bull case / bear case**")
            L += _cases(d["ticker"], d["price"], d["ma50"], d["ma200"], d["hi52"], d["lo52"])
    return "\n".join(L)


# ---------------------------------------------------------------- plain-text preview (CLI)

def _fmt_pct(v):
    return "n/a" if v is None else "%+.2f%%" % v


def preview(r):
    if r["mode"] == "overview":
        lines = ["Market overview (%s)" % (r["data"]["market_state"] or "?")]
        for row in r["data"]["rows"]:
            if row.get("error"):
                lines.append("%-5s no data" % row["ticker"])
                continue
            lines.append("%-5s %9.2f  1D %s  1M %s  3M %s  RS1M %s" % (
                row["ticker"], row["price"], _fmt_pct(row["chg_pct"]), _fmt_pct(row["r1m"]), _fmt_pct(row["r3m"]),
                _fmt_pct(row.get("rs1m"))))
        return "\n".join(lines)
    d = r["data"]
    return "\n".join([
        "%s (%s) %s  %.2f  %s  state=%s" % (d["ticker"], d["name"], d["type"], d["price"], _fmt_pct(d["chg_pct"]), d["market_state"]),
        "52w %.2f-%.2f  YTD %s 1M %s 3M %s 1Y %s" % (d["lo52"], d["hi52"], _fmt_pct(d["ytd"]), _fmt_pct(d["r1m"]),
                                                    _fmt_pct(d["r3m"]), _fmt_pct(d["r1y"])),
        "MA50 %s MA200 %s RSI %s  vol %s vs avg %s" % (d["ma50"] and round(d["ma50"], 2), d["ma200"] and round(d["ma200"], 2),
                                                      d["rsi"] and round(d["rsi"]), d["vol"], d["avg_vol"]),
        "ER %s AUM %s holdings %s sectors %s" % (d["expense_ratio"], d["aum"], [h[0] for h in d["holdings"]], d["sectors"][:3]),
    ])


if __name__ == "__main__":
    q = sys.argv[1] if len(sys.argv) > 1 else "SPY"
    ext = "--extended" in sys.argv
    res = research(q, "extended" if ext else "quick")
    print(preview(res))
    if ext:
        if os.environ.get("ANTHROPIC_API_KEY"):
            try:
                text, model = ai_brief(res)
                print("\n--- AI brief (%s) ---\n%s" % (model, text))
            except Exception as e:
                print("AI brief failed: %s: %s" % (type(e).__name__, e))
        else:
            print("\n--- automated read (rules-based, free) ---\n%s" % rules_brief(res))
