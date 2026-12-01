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


# ---------------------------------------------------------------- intraday (day trading)

OR_MINUTES = 15  # opening range: 9:30-9:45 New York


def _atr(bars, n=14):
    trs = []
    for i, b in enumerate(bars):
        pc = bars[i - 1]["c"] if i else b["c"]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
    if not trs:
        return None
    if len(trs) < n:
        return sum(trs) / len(trs)
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def intraday(ticker):
    """Today's session on 5-minute bars (pre-market included): gap, VWAP, opening range and
    breakout status, relative volume at this time of day, 5m ATR, previous-day levels."""
    d = _get_json("https://query2.finance.yahoo.com/v8/finance/chart/%s?range=5d&interval=5m&includePrePost=true"
                  % urllib.parse.quote(ticker))
    res = (d.get("chart") or {}).get("result")
    if not res:
        raise InvalidTicker("no intraday data")
    r = res[0]
    meta = r["meta"]
    q = r["indicators"]["quote"][0]
    now = dt.datetime.now(NY)
    bars = []
    for i, t in enumerate(r.get("timestamp") or []):
        c = q["close"][i]
        if c is None:
            continue
        tt = dt.datetime.fromtimestamp(t, NY)
        bars.append({"t": tt, "o": q["open"][i] or c, "h": q["high"][i] or c, "l": q["low"][i] or c, "c": c,
                     "v": (q.get("volume") or [0])[i] or 0})
    if not bars:
        raise InvalidTicker("no intraday data")

    def is_reg(b, end_hm=(16, 0)):
        hm = (b["t"].hour, b["t"].minute)
        return (9, 30) <= hm < end_hm

    reg_days = sorted({b["t"].date() for b in bars if is_reg(b)})
    if not reg_days:
        raise InvalidTicker("no regular-session data")
    day = reg_days[-1]
    per = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    start = dt.datetime.fromtimestamp(per["start"], NY) if per.get("start") else None
    end = dt.datetime.fromtimestamp(per["end"], NY) if per.get("end") else None
    if not end or end.date() != day:
        end = dt.datetime.combine(day, dt.time(16, 0), NY)
    end_hm = (end.hour, end.minute)
    today = [b for b in bars if b["t"].date() == day]
    pre = [b for b in today if (b["t"].hour, b["t"].minute) < (9, 30)]
    done = lambda b: b["t"] + dt.timedelta(minutes=5) <= now  # completed bars only
    reg = [b for b in today if is_reg(b, end_hm) and done(b)] or [b for b in today if is_reg(b, end_hm)]
    prev_days = [x for x in reg_days if x < day]
    prev = [b for b in bars if prev_days and b["t"].date() == prev_days[-1] and is_reg(b)]

    state = _state_from_meta(meta)
    live = state == "REGULAR" and now.date() == day
    price = meta.get("regularMarketPrice") or reg[-1]["c"]
    prev_close = meta.get("previousClose") or (prev[-1]["c"] if prev else reg[0]["o"])
    vol = sum(b["v"] for b in reg)
    pv = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in reg)
    vwap = pv / vol if vol else None

    or_end = dt.datetime.combine(day, dt.time(9, 30), NY) + dt.timedelta(minutes=OR_MINUTES)
    orb = [b for b in reg if b["t"] < or_end]
    or_complete = bool(orb) and (not live or now >= or_end)
    orh = max(b["h"] for b in orb) if orb else None
    orl = min(b["l"] for b in orb) if orb else None
    trig_long = trig_short = None
    if or_complete:
        for b in reg:
            if b["t"] < or_end:
                continue
            if trig_long is None and b["c"] > orh:
                trig_long = {"time": (b["t"] + dt.timedelta(minutes=5)).strftime("%H:%M"), "price": b["c"]}
            if trig_short is None and b["c"] < orl:
                trig_short = {"time": (b["t"] + dt.timedelta(minutes=5)).strftime("%H:%M"), "price": b["c"]}

    # Relative volume: today's cumulative regular volume vs the average at the same time of day
    rvol = None
    if reg and prev_days:
        cut = (reg[-1]["t"].hour, reg[-1]["t"].minute)
        past = []
        for pdy in prev_days[-4:]:
            v = sum(b["v"] for b in bars if b["t"].date() == pdy and is_reg(b) and (b["t"].hour, b["t"].minute) <= cut)
            if v:
                past.append(v)
        if past and vol:
            rvol = vol / (sum(past) / len(past))

    reg_all = [b for b in bars if is_reg(b)]
    # Pre-market of a NEWER day (today, before the bell): gap vs the last close
    later = [b for b in bars if b["t"].date() > day and (b["t"].hour, b["t"].minute) < (9, 30)]
    pre_now = None
    if later:
        last_close = reg[-1]["c"] if reg else price
        pre_now = {"date": later[-1]["t"].date(), "price": later[-1]["c"], "high": max(b["h"] for b in later),
                   "low": min(b["l"] for b in later), "gap_pct": (later[-1]["c"] / last_close - 1) * 100,
                   "vol": sum(b["v"] for b in later)}
    return {
        "pre_now": pre_now,
        "session_date": day, "state": state, "live": live, "price": price, "prev_close": prev_close,
        "open": reg[0]["o"] if reg else None, "hod": max(b["h"] for b in reg) if reg else None,
        "lod": min(b["l"] for b in reg) if reg else None, "vwap": vwap,
        "gap_pct": ((reg[0]["o"] / prev_close - 1) * 100) if reg and prev_close else None,
        "chg_pct": (price / prev_close - 1) * 100 if prev_close else None,
        "pmh": max(b["h"] for b in pre) if pre else None, "pml": min(b["l"] for b in pre) if pre else None,
        "pdh": max(b["h"] for b in prev) if prev else None, "pdl": min(b["l"] for b in prev) if prev else None,
        "orh": orh, "orl": orl, "or_complete": or_complete, "trig_long": trig_long, "trig_short": trig_short,
        "rvol": rvol, "atr5": _atr(reg_all[-60:]), "close_at": end, "flat_by": end - dt.timedelta(minutes=5),
        "start_at": start if start and start.date() == day else dt.datetime.combine(day, dt.time(9, 30), NY),
        "early_close": end_hm < (16, 0), "now": now,
    }


def orb_setups(i, max_loss=None):
    """Opening-range breakout plans (long above the range high, short below the range low):
    stop at the range midpoint, target 2R. Status says whether a 5m close has triggered it."""
    if not i or not i["or_complete"] or i["orh"] is None:
        return []
    mid = (i["orh"] + i["orl"]) / 2
    past_flat = i["live"] and i["now"] >= i["flat_by"]
    out = []
    for side, lvl, trig in (("LONG", i["orh"], i["trig_long"]), ("SHORT", i["orl"], i["trig_short"])):
        entry = trig["price"] if trig else lvl
        risk = abs(entry - mid)
        if risk <= 0:
            continue
        target = entry + 2 * risk if side == "LONG" else entry - 2 * risk
        if past_flat or not i["live"]:
            status = "session over" if not i["live"] else "past flat-by time"
            status = ("triggered %s at %.2f (%s)" % (trig["time"], trig["price"], status)) if trig else status
        elif trig:
            failed = (i["price"] < mid) if side == "LONG" else (i["price"] > mid)
            status = "triggered %s at %.2f%s" % (trig["time"], trig["price"], ", now FAILED (back through the midpoint)" if failed else "")
        else:
            status = "waiting for a 5m close %s %.2f" % ("above" if side == "LONG" else "below", lvl)
        s = {"side": side, "entry": entry, "stop": mid, "target": target, "risk": risk, "status": status}
        if max_loss:
            s["shares"] = int(max_loss // risk)
            s["loss"] = s["shares"] * risk
        out.append(s)
    return out


def top_picks(rows, n=3, max_loss=None):
    """Rank ETFs for a long day trade by fixed rules. Returns (picks, skipped_reasons).

    Eligible only if: opening range complete, price above VWAP, and either an opening-range
    breakout up that hasn't failed (price still above the range midpoint) or price within
    0.3 x the range of the range high (a breakout to watch). Excluded if price already
    reached the 2R target (move done) or the range broke down without recovering.
    Score = 2 x strength vs SPY today + % above VWAP + volume bonus (RVOL above 1, capped)
            + 1 for a confirmed breakout - 1 if extended (> 1R past the breakout price)."""
    picks, skipped = [], {}
    for x in rows:
        if x.get("error") or not x.get("or_complete") or x.get("orh") is None or not x.get("vwap"):
            continue
        t, price = x["ticker"], x["price"]
        mid = (x["orh"] + x["orl"]) / 2
        rng = x["orh"] - x["orl"]
        if price < x["vwap"]:
            skipped[t] = "below VWAP"
            continue
        trig = x.get("trig_long")
        if trig:
            if price <= mid:
                skipped[t] = "breakout failed (back below range midpoint)"
                continue
            entry_ref = trig["price"]
        elif price >= x["orh"] - 0.3 * rng:
            entry_ref = x["orh"]  # not broken out yet: entry is a 5m close above the range high
        else:
            skipped[t] = "no breakout and not near the range high"
            continue
        risk = entry_ref - mid
        if risk <= 0:
            continue
        target = entry_ref + 2 * risk
        if price >= target:
            skipped[t] = "already hit its 2R target (move done)"
            continue
        if x.get("trig_short") and not trig:
            skipped[t] = "broke down first"
            continue
        extended = trig and price > entry_ref + risk
        rv = x.get("rvol") or 1.0
        score = 2 * (x.get("rs_today") or 0) + (x.get("vs_vwap") or 0) + min(max(rv - 1, 0), 1.5) \
            + (1 if trig else 0) - (1 if extended else 0)
        # If already triggered, a fresh entry now uses the current price with the same stop.
        entry = price if trig else x["orh"]
        risk_now = entry - mid
        p = {"ticker": t, "name": SECTORS.get(t, ""), "score": score, "price": price, "entry": entry,
             "stop": mid, "target": entry + 2 * risk_now, "risk": risk_now, "triggered": bool(trig),
             "trig_time": trig["time"] if trig else None, "extended": bool(extended), "rvol": x.get("rvol"),
             "rs_today": x.get("rs_today"), "vs_vwap": x.get("vs_vwap"), "chg_pct": x.get("chg_pct")}
        if max_loss and risk_now > 0:
            p["shares"] = int(max_loss // risk_now)
            p["loss"] = p["shares"] * risk_now
        picks.append(p)
    picks.sort(key=lambda p: -p["score"])
    return picks[:n], skipped


def holdings_today(symbols):
    """Today's % change for a few holdings (one spark request). {} on failure."""
    if not symbols:
        return {}
    try:
        d = _get_json("https://query1.finance.yahoo.com/v7/finance/spark?symbols=%s&range=1d&interval=1d"
                      % urllib.parse.quote(",".join(symbols)))
        out = {}
        for r in (d.get("spark") or {}).get("result") or []:
            m = r["response"][0]["meta"]
            p, pc = m.get("regularMarketPrice"), m.get("chartPreviousClose") or m.get("previousClose")
            if p and pc:
                out[r["symbol"]] = (p / pc - 1) * 100
        return out
    except Exception:
        return {}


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
        "vol": vol, "avg_vol": avg_vol, "ma50": ma50, "ma200": ma200, "rsi": rsi(closes), "atr_d": _atr(bars[-40:]),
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
    """Intraday snapshot of the broad and sector ETFs, with today's strength vs SPY."""
    rows = []
    for t in BROAD + list(SECTORS):
        try:
            x = intraday(t)
            x.update(ticker=t, name=SECTORS.get(t, ""))
            rows.append(x)
        except Exception:
            rows.append({"ticker": t, "error": True})
        time.sleep(0.15)
    spy = next((r for r in rows if r["ticker"] == "SPY" and not r.get("error")), None)
    for r in rows:
        if spy and not r.get("error") and r.get("chg_pct") is not None:
            r["rs_today"] = r["chg_pct"] - (spy["chg_pct"] or 0)
            r["vs_vwap"] = ((r["price"] / r["vwap"] - 1) * 100) if r.get("vwap") else None
    return {"rows": rows, "spy": spy, "market_state": spy["state"] if spy else ""}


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
    # Universe scan for the "Top 3 for today" section (shared cache with /market overview)
    if mode == "overview":
        out["universe"] = data["rows"]
    else:
        try:
            ov, _ = _cached(("data", "overview"), overview_data)
            out["universe"] = ov["rows"]
        except Exception as e:
            out["universe"] = None
            out["notes"].append("Top-3 scan unavailable (%s)." % type(e).__name__)
    if mode == "ticker":
        try:
            out["intra"], _ = _cached(("intra", key), lambda: intraday(key))
        except Exception as e:
            out["intra"] = None
            out["notes"].append("Intraday data unavailable (%s); showing daily data only." % type(e).__name__)
        syms = [h[0] for h in data["holdings"][:5] if h[0]]
        out["holdings_today"], _ = _cached(("hold", key), lambda: holdings_today(syms)) if syms else ({}, False)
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

SYSTEM_PROMPT = """You are a market analyst writing a short DAY-TRADING brief for a Discord channel about US index and sector ETFs. Readers trade intraday and are flat by the close.

Write only from the data block and from news you find with the web_search tool (use it for today's market-moving news, today's scheduled data and earnings, and anything unusual in the ticker; prefer Reuters, CNBC, Bloomberg, Yahoo Finance, AP, WSJ). Never invent prices, figures, causes or events. If a move has no supported catalyst, say so. When you cite news, name the outlet in brackets, e.g. [Reuters].

Focus on today's session: price vs VWAP, the 9:30-9:45 opening range and any breakout, the gap, relative volume, how much of the daily ATR is used, and the intraday levels in the data (pre-market high/low, previous-day high/low, high/low of day). Use the daily trend only as background.

You give analysis, not advice: never tell the reader to buy, sell, hold, enter or exit, never present a level as a recommendation, and never tailor anything to a person's situation. Describe conditions ("if price holds X, the next level is Y").

Format (Discord markdown, no tables, no preamble, at most about 2,500 characters). Use exactly these bold headings, in this order:
**Bias & what's driving it** (1-3 bullets: intraday bias from VWAP/opening range, tied to cited news or data)
**Levels to watch** (support and resistance from the data, nearest first)
**Volume & volatility** (RVOL, ATR used, VIX; what it means for follow-through and stop room)
**Sector rotation** (overview mode only: today's leaders/laggards vs SPY and risk-on/risk-off; omit for a single ticker)
**Timing & catalysts** (time left, scheduled events today with times, risks)
**If / then** (one bull and one bear intraday scenario, both conditional, with levels)"""


def _data_block(r):
    """Compact JSON of the gathered data for the model."""
    def rnd(v, n=2):
        return round(v, n) if isinstance(v, (int, float)) else v
    if r["mode"] == "overview":
        rows = [{k: (rnd(v) if not isinstance(v, (dt.datetime, dt.date)) else v.isoformat()) for k, v in row.items() if k != "now"}
                for row in r["data"]["rows"] if not row.get("error")]
        payload = {"mode": "overview", "market_state": r["data"]["market_state"], "etfs": rows}
    else:
        d = r["data"]
        payload = {k: rnd(v) for k, v in d.items() if k not in ("holdings", "sectors", "market_time")}
        payload["market_time_utc"] = d["market_time"].isoformat()
        i = r.get("intra") or {}
        payload["intraday"] = {k: (rnd(v) if not isinstance(v, (dt.datetime, dt.date)) else v.isoformat())
                               for k, v in i.items() if k not in ("now",)}
        payload["holdings_today_pct"] = {k: rnd(v) for k, v in (r.get("holdings_today") or {}).items()}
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
    return "–" if v is None else "%.2f" % v


def _events_today_lines(r):
    m = r.get("macro") or {}
    ev = m.get("events")
    out = []
    if m.get("VIX"):
        v, ch = m["VIX"]
        out.append("• VIX %.1f (%+.1f): %s." % (v, ch, "calm, smaller intraday swings" if v < 16 else
                                                 "elevated, wider intraday swings: give stops room or trade smaller" if v < 25 else
                                                 "stressed, very wide swings: size down"))
    if m.get("US10Y"):
        y, ch = m["US10Y"]
        if abs(ch) >= 0.05:
            out.append("• 10-year yield %s %.2f pts (%.2f%%): watch rate-sensitive groups (tech, real estate, utilities)." % (
                "up" if ch > 0 else "down", abs(ch), y))
    if ev:
        now = dt.datetime.now(UTC)
        today = [x for x in ev if x[0].astimezone(NY).date() == now.astimezone(NY).date()]
        for w, t, f, p in today[:3]:
            out.append("• ⚠️ %s at <t:%d:t>: no new entries 30 min either side." % (t, int(w.timestamp())))
        later = [x for x in ev if x not in today]
        if later:
            out.append("• Later this week: " + "; ".join("%s <t:%d:f>" % (t, int(w.timestamp())) for w, t, f, p in later[:3]) + ".")
    elif ev == []:
        out.append("• No USD high-impact data left this week.")
    return out


def _intraday_read(name, i, atr_d=None):
    """Bias, levels and scenarios for one instrument from its intraday data."""
    L = []
    price, vw = i["price"], i["vwap"]
    above_vw = vw is not None and price >= vw
    orb_up, orb_dn = i["trig_long"], i["trig_short"]
    if i["or_complete"]:
        orb_state = ("above the opening range" if price > i["orh"] else "below the opening range" if price < i["orl"] else "inside the opening range")
    else:
        orb_state = "opening range still forming"
    score = (1 if above_vw else -1 if vw is not None else 0) + (1 if price > (i["orh"] or 1e18) else -1 if price < (i["orl"] or -1e18) else 0)
    bias = "LONG bias" if score >= 2 else "SHORT bias" if score <= -2 else "NEUTRAL / chop"
    L.append("**Bias: %s**" % bias)
    L.append("• Price %s VWAP (%s) and %s." % ("above" if above_vw else "below", _p2(vw), orb_state))
    if i["gap_pct"] is not None and abs(i["gap_pct"]) >= 0.3:
        filled = (i["lod"] is not None and i["lod"] <= i["prev_close"]) if i["gap_pct"] > 0 else (i["hod"] is not None and i["hod"] >= i["prev_close"])
        L.append("• Gapped %s %.2f%% at the open; the gap %s (prev. close %s)." % (
            "up" if i["gap_pct"] > 0 else "down", abs(i["gap_pct"]), "has filled" if filled else "is still open", _p2(i["prev_close"])))
    if orb_up and orb_dn:
        first, second = sorted([(orb_up["time"], "up"), (orb_dn["time"], "down")])
        L.append("• Opening range broke both ways (%s %s, then %s %s): a two-sided, choppy session so far." % (first[1], first[0], second[1], second[0]))
    L.append("\n**Levels to watch**")
    above = sorted([(v, n) for n, v in (("prev. day high", i["pdh"]), ("pre-market high", i["pmh"]), ("high of day", i["hod"]),
                                         ("opening-range high", i["orh"]), ("VWAP", vw)) if v is not None and v > price])[:3]
    below = sorted([(v, n) for n, v in (("prev. day low", i["pdl"]), ("pre-market low", i["pml"]), ("low of day", i["lod"]),
                                         ("opening-range low", i["orl"]), ("VWAP", vw), ("prev. close", i["prev_close"])) if v is not None and v < price],
                   reverse=True)[:3]
    if above:
        L.append("• Resistance: " + ", ".join("%s (%s)" % (_p2(v), n) for v, n in above) + ".")
    if below:
        L.append("• Support: " + ", ".join("%s (%s)" % (_p2(v), n) for v, n in below) + ".")
    L.append("\n**Volume & volatility**")
    if i["rvol"]:
        L.append("• Relative volume %.2f× normal for this time: %s." % (i["rvol"], "strong participation, moves more likely to follow through" if i["rvol"] >= 1.5 else
                                                                           "thin, breakouts more likely to fail" if i["rvol"] < 0.7 else "normal participation"))
    if atr_d and i["hod"] is not None:
        used = (i["hod"] - i["lod"]) / atr_d * 100
        L.append("• Day range %s = %.0f%% of the daily ATR (%s)%s." % (_p2(i["hod"] - i["lod"]), used, _p2(atr_d),
                 ": most of a normal day's move is done, chasing is riskier" if used >= 80 else ": room left for movement" if used <= 50 else ""))
    if i["atr5"]:
        L.append("• Typical 5-minute move: %s. A stop tighter than that is likely noise." % _p2(i["atr5"]))
    L.append("\n**If / then (intraday)**")
    ref = vw if vw is not None else price
    ups = sorted(v for v in (i["pdh"], i["pmh"], i["hod"], i["orh"]) if v is not None and v > max(price, ref))
    dns = sorted((v for v in (i["pdl"], i["pml"], i["lod"], i["orl"], i["prev_close"]) if v is not None and v < min(price, ref)), reverse=True)
    up_t = ups[0] if ups else None  # next level beyond VWAP on the upside
    dn_t = dns[0] if dns else None  # next level beyond VWAP on the downside
    if vw is not None:
        if above_vw:
            L.append("• Bull: holds above VWAP %s%s → next %s." % (_p2(vw), (" and the opening-range high %s" % _p2(i["orh"])) if i["orh"] and price > i["orh"] else "", _p2(up_t) if up_t else "new highs"))
            L.append("• Bear: a 5m close back below VWAP %s → the bias flips; next %s." % (_p2(vw), _p2(dn_t) if dn_t else "the low of day"))
        else:
            L.append("• Bull: reclaims VWAP %s on a 5m close → the bias flips up; next %s." % (_p2(vw), _p2(up_t) if up_t else "the high of day"))
            L.append("• Bear: stays below VWAP %s → next %s." % (_p2(vw), _p2(dn_t) if dn_t else "new lows"))
    return L


def rules_brief(r):
    """A day-trading read of the gathered data with fixed rules. No AI, no invented causes."""
    news = r.get("news") or []
    L = []
    if r["mode"] == "overview":
        rows = [x for x in r["data"]["rows"] if not x.get("error")]
        spy = r["data"]["spy"]
        sect = sorted([x for x in rows if x["ticker"] in SECTORS and x.get("rs_today") is not None], key=lambda x: -x["rs_today"])
        if spy:
            L.append("**Tape**")
            above = sum(1 for x in sect if x.get("vs_vwap") is not None and x["vs_vwap"] >= 0)
            L.append("• SPY %+.2f%% today, %s VWAP; %d/11 sectors above their VWAP." % (spy["chg_pct"], "above" if spy["price"] >= (spy["vwap"] or 0) else "below", above))
            qqq = next((x for x in rows if x["ticker"] == "QQQ"), None)
            iwm = next((x for x in rows if x["ticker"] == "IWM"), None)
            if qqq and iwm:
                lead = max((("QQQ (tech/growth)", qqq["chg_pct"]), ("IWM (small caps)", iwm["chg_pct"]), ("SPY", spy["chg_pct"])), key=lambda x: x[1])
                L.append("• Leading index today: %s %+.2f%%." % lead)
        if sect:
            L.append("\n**Sector rotation (today vs SPY)**")
            L.append("• Strongest: " + ", ".join("%s %s (%+.1f)" % (x["ticker"], SECTORS[x["ticker"]], x["rs_today"]) for x in sect[:3]) + ".")
            L.append("• Weakest: " + ", ".join("%s %s (%+.1f)" % (x["ticker"], SECTORS[x["ticker"]], x["rs_today"]) for x in sect[-3:][::-1]) + ".")
            dfn = [x["rs_today"] for x in sect if x["ticker"] in DEFENSIVE]
            cyc = [x["rs_today"] for x in sect if x["ticker"] in CYCLICAL]
            if dfn and cyc:
                gap = sum(dfn) / len(dfn) - sum(cyc) / len(cyc)
                L.append("• Defensives vs cyclicals today: %+.1f pts → %s." % (gap, "risk-off (money hiding in safety)" if gap > 0.3 else
                                                                            "risk-on (money chasing growth)" if gap < -0.3 else "no clear rotation"))
            strong_rv = [x["ticker"] for x in sect if x.get("rvol") and x["rvol"] >= 1.5]
            if strong_rv:
                L.append("• Unusual volume (≥1.5× RVOL): %s." % ", ".join(strong_rv))
        if spy:
            L.append("\n**SPY**")
            L += _intraday_read("SPY", spy)
    else:
        d, i = r["data"], r.get("intra")
        if i:
            L += _intraday_read(d["ticker"], i, d.get("atr_d"))
        else:
            L.append("**Intraday data unavailable**: daily context only. 50-day %s, 200-day %s, RSI %s." % (
                _p2(d["ma50"]), _p2(d["ma200"]), "%.0f" % d["rsi"] if d["rsi"] else "n/a"))
        ht = r.get("holdings_today") or {}
        if ht:
            best = max(ht.items(), key=lambda x: x[1])
            worst = min(ht.items(), key=lambda x: x[1])
            L.append("\n**Holdings**")
            L.append("• Top holdings today: best %s %+.1f%%, worst %s %+.1f%%. The biggest holdings drive the ETF's intraday moves." % (best[0], best[1], worst[0], worst[1]))
    L.append("\n**Timing & catalysts**")
    i0 = r["data"]["spy"] if r["mode"] == "overview" else r.get("intra")
    if i0 and i0["live"]:
        left = int((i0["close_at"] - i0["now"]).total_seconds() // 60)
        L.append("• %d min to the close%s; flat by %s ET." % (left, " (early close today)" if i0["early_close"] else "", i0["flat_by"].strftime("%H:%M")))
    elif i0 and i0["early_close"]:
        L.append("• That session closed early at %s ET." % i0["close_at"].strftime("%H:%M"))
    L += _events_today_lines(r)
    for h in news[:3]:
        L.append("• Headline: %s" % h["title"])
    if news:
        L.append("_Headlines are context, not confirmed causes._")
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
            lines.append("%-5s %9.2f  today %s  vsVWAP %s  vsSPY %s  ORB %s  RVOL %s" % (
                row["ticker"], row["price"], _fmt_pct(row["chg_pct"]), _fmt_pct(row.get("vs_vwap")), _fmt_pct(row.get("rs_today")),
                ("U" if row.get("trig_long") else "") + ("D" if row.get("trig_short") else "") or "-",
                ("%.2f" % row["rvol"]) if row.get("rvol") else "-"))
        return "\n".join(lines)
    d, i = r["data"], r.get("intra") or {}
    return "\n".join([
        "%s (%s) %.2f  %s  state=%s" % (d["ticker"], d["name"], d["price"], _fmt_pct(d["chg_pct"]), d["market_state"]),
        "VWAP %s  OR %s-%s  gap %s  RVOL %s  PDH/PDL %s/%s  PMH/PML %s/%s" % (
            _p2(i.get("vwap")), _p2(i.get("orl")), _p2(i.get("orh")), _fmt_pct(i.get("gap_pct")),
            ("%.2f" % i["rvol"]) if i.get("rvol") else "-", _p2(i.get("pdh")), _p2(i.get("pdl")), _p2(i.get("pmh")), _p2(i.get("pml"))),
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
