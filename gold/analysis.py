"""Gold (XAUUSD) briefing: market, macro, news, calendar, levels, order blocks, setups.

Standard-library Python only. Data is free and unofficial:
  - spot price: api.gold-api.com (XAU)
  - bars: Yahoo Finance gold futures GC=F on 1D, 4H (built from 1h), 15m and 5m,
    shifted to spot by the live futures-spot gap so every level reads in XAUUSD terms
  - method: 1D + 4H give the bias, 15m gives the zones, 5m gives the entry trigger
  - macro: Yahoo DX-Y.NYB (dollar index), ^TNX (US 10y yield), SI=F (silver),
    ES=F (S&P 500 futures), ^VIX
  - headlines: Yahoo Finance RSS for GC=F
  - calendar: Forex Factory weekly JSON (nfs.faireconomy.media), USD high impact

Run:  python3 gold/analysis.py              # print the briefing
      python3 gold/analysis.py --webhook URL  # also post it to a Discord webhook

Nothing here places an order. Setups are rules-based zones, not advice.
"""
import datetime as dt
import json
import math
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

UA = {"User-Agent": "Mozilla/5.0 (compatible; gold-briefing/1.0)"}
RO = ZoneInfo("Europe/Bucharest")
NY = ZoneInfo("America/New_York")
UTC = dt.timezone.utc

# Contract size: most CFD brokers (XTB GOLD included) use 100 oz per 1.00 lot, so
# 0.01 lot = 1 oz ($1 per $1 move) and 0.001 lot = 0.1 oz. Check your broker's spec and minimum.
OZ_PER_LOT = 100.0
LOT_STEP = 0.001


# ---------------------------------------------------------------- data

def _get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def bars(symbol, rng, interval):
    """List of dicts t (aware UTC), o, h, l, c, v. Skips null bars."""
    url = "https://query2.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s" % (symbol, rng, interval)
    for attempt in range(2):
        try:
            d = json.loads(_get(url))["chart"]["result"][0]
            break
        except Exception:
            if attempt:
                raise
            time.sleep(2)
            url = url.replace("query2", "query1")
    q = d["indicators"]["quote"][0]
    out = []
    for i, t in enumerate(d.get("timestamp") or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        out.append({"t": dt.datetime.fromtimestamp(t, UTC), "o": o, "h": h, "l": l, "c": c,
                    "v": (q.get("volume") or [0] * len(d["timestamp"]))[i] or 0})
    return out, d["meta"]


def spot():
    try:
        d = json.loads(_get("https://api.gold-api.com/price/XAU", timeout=10))
        return float(d["price"]), d.get("updatedAt")
    except Exception:
        return None, None


def quote_change(symbol):
    try:
        b, m = bars(symbol, "5d", "1d")
        last = m.get("regularMarketPrice") or b[-1]["c"]
        prev = m.get("chartPreviousClose") or (b[-2]["c"] if len(b) > 1 else last)
        if len(b) >= 2:
            prev = b[-2]["c"]
        return last, (last - prev) / prev * 100 if prev else 0.0
    except Exception:
        return None, None


RELEVANT = ("gold", "bullion", "xau", "precious", "fed", "federal reserve", "powell", "inflation", "pce", "cpi",
            "dollar", "treasury", "yield", "rate", "jobs", "payroll", "gdp", "safe haven", "safe-haven", "central bank")
NOISE = ("drill", "drilling", "acquire", "acquisition", "mining corp", "exploration", "royalt", "convertible",
         "resources inc", "mineração", "assay", "high-grade", "strikes", "guidance", "bargain", "(tsx", "(asx",
         "(nyse", "(nasdaq", "tsx:", "asx:", "project", "ventures", "mining", "miner", "metals ltd", "interest in",
         "expansion", "roundtable", "copper", "gold-rich", "deposit", "ounces", "gold mine", "mou ", "mine revival")


def headlines(hours=24, limit=6):
    try:
        root = ET.fromstring(_get("https://feeds.finance.yahoo.com/rss/2.0/headline?s=GC=F&region=US&lang=en-US"))
    except Exception:
        return []
    now = dt.datetime.now(UTC)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate") or ""
        try:
            when = dt.datetime.strptime(pub[:25], "%a, %d %b %Y %H:%M:%S").replace(tzinfo=UTC)
        except Exception:
            when = None
        if when and now - when > dt.timedelta(hours=hours):
            continue
        low = title.lower()
        if not any(k in low for k in RELEVANT) or any(k in low for k in NOISE):
            continue
        out.append((when, title, link))
    out.sort(key=lambda x: x[0] or now, reverse=True)
    return out[:limit]


def calendar(hours_ahead=36):
    try:
        ev = json.loads(_get("https://nfs.faireconomy.media/ff_calendar_thisweek.json"))
    except Exception:
        return None
    now = dt.datetime.now(UTC)
    out = []
    for e in ev:
        if e.get("country") != "USD" or e.get("impact") not in ("High", "Medium"):
            continue
        try:
            when = dt.datetime.fromisoformat(e["date"]).astimezone(UTC)
        except Exception:
            continue
        if now - dt.timedelta(hours=2) <= when <= now + dt.timedelta(hours=hours_ahead):
            out.append((when, e["impact"], e["title"], e.get("forecast") or "", e.get("previous") or ""))
    out.sort()
    return out


# ---------------------------------------------------------------- indicators

def ema(vals, n):
    k = 2 / (n + 1)
    out, e = [], None
    for v in vals:
        e = v if e is None else v * k + e * (1 - k)
        out.append(e)
    return out


def atr(b, n=14):
    trs = []
    for i, x in enumerate(b):
        pc = b[i - 1]["c"] if i else x["c"]
        trs.append(max(x["h"] - x["l"], abs(x["h"] - pc), abs(x["l"] - pc)))
    if len(trs) < n:
        return sum(trs) / max(len(trs), 1)
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def rsi(closes, n=14):
    if len(closes) <= n:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def swings(b, k=3):
    """Fractal swing highs / lows: index list."""
    hi, lo = [], []
    for i in range(k, len(b) - k):
        if all(b[i]["h"] >= b[j]["h"] for j in range(i - k, i + k + 1)):
            hi.append(i)
        if all(b[i]["l"] <= b[j]["l"] for j in range(i - k, i + k + 1)):
            lo.append(i)
    return hi, lo


def order_blocks(b, a):
    """Simple order blocks on 1h bars.

    Bullish OB: the last bearish candle before an impulsive up-move (3 bars net
    >= 1.5 ATR) that also breaks the prior 10-bar high. Zone = that candle's
    low..high. Bearish OB mirrors it. An OB is dropped once price closes
    through it (mitigated); it is marked 'tested' if price has traded into it.
    """
    obs = []
    n = len(b)
    for i in range(10, n - 3):
        up = b[i + 3]["c"] - b[i]["c"]
        prior_hi = max(x["h"] for x in b[i - 10:i + 1])
        prior_lo = min(x["l"] for x in b[i - 10:i + 1])
        if up >= 1.5 * a and max(x["h"] for x in b[i + 1:i + 4]) > prior_hi:
            for j in range(i, max(i - 4, 0), -1):
                if b[j]["c"] < b[j]["o"]:
                    obs.append({"type": "bull", "lo": b[j]["l"], "hi": b[j]["h"], "i": j})
                    break
        if -up >= 1.5 * a and min(x["l"] for x in b[i + 1:i + 4]) < prior_lo:
            for j in range(i, max(i - 4, 0), -1):
                if b[j]["c"] > b[j]["o"]:
                    obs.append({"type": "bear", "lo": b[j]["l"], "hi": b[j]["h"], "i": j})
                    break
    live = {}
    for ob in obs:
        after = b[ob["i"] + 4:]
        if ob["type"] == "bull":
            if any(x["c"] < ob["lo"] for x in after):
                continue
            ob["tested"] = any(x["l"] <= ob["hi"] for x in after)
        else:
            if any(x["c"] > ob["hi"] for x in after):
                continue
            ob["tested"] = any(x["h"] >= ob["lo"] for x in after)
        live[(ob["type"], round(ob["lo"], 1), round(ob["hi"], 1))] = ob
    return list(live.values())


def fvgs(b):
    """Unfilled fair value gaps (3-candle imbalances) on 1h bars."""
    out = []
    for i in range(1, len(b) - 1):
        if b[i + 1]["l"] > b[i - 1]["h"]:
            g = {"type": "bull", "lo": b[i - 1]["h"], "hi": b[i + 1]["l"], "i": i}
            if not any(x["l"] <= g["lo"] for x in b[i + 2:]):
                out.append(g)
        if b[i + 1]["h"] < b[i - 1]["l"]:
            g = {"type": "bear", "lo": b[i + 1]["h"], "hi": b[i - 1]["l"], "i": i}
            if not any(x["h"] >= g["hi"] for x in b[i + 2:]):
                out.append(g)
    return out


# ---------------------------------------------------------------- analysis

TFS = ("1D", "4H", "15m", "5m")


def resample(b, hours=4):
    """Aggregate 1h bars into N-hour bars aligned to UTC (00, 04, 08, ...)."""
    out, cur, key = [], None, None
    for x in b:
        k = x["t"].replace(minute=0, second=0, microsecond=0, hour=x["t"].hour // hours * hours)
        if k != key:
            if cur:
                out.append(cur)
            key, cur = k, {"t": k, "o": x["o"], "h": x["h"], "l": x["l"], "c": x["c"], "v": x["v"]}
        else:
            cur["h"], cur["l"], cur["c"], cur["v"] = max(cur["h"], x["h"]), min(cur["l"], x["l"]), x["c"], cur["v"] + x["v"]
    if cur:
        out.append(cur)
    return out


def _trend(p, e20, e50):
    if p > e20 > e50:
        return "bullish"
    if p < e20 < e50:
        return "bearish"
    return "mixed"


def tf_summary(b, px_fut):
    """Trend, momentum, volatility and nearest zones for one timeframe (futures prices)."""
    c = [x["c"] for x in b]
    a = atr(b)
    e20, e50 = ema(c, 20)[-1], ema(c, 50)[-1]
    obs = order_blocks(b, a)
    gaps = fvgs(b)
    bear = sorted([o for o in obs if o["type"] == "bear" and o["lo"] > px_fut], key=lambda o: o["lo"])
    bull = sorted([o for o in obs if o["type"] == "bull" and o["hi"] < px_fut], key=lambda o: -o["hi"])
    gbear = sorted([g for g in gaps if g["type"] == "bear" and g["lo"] > px_fut], key=lambda g: g["lo"])
    gbull = sorted([g for g in gaps if g["type"] == "bull" and g["hi"] < px_fut], key=lambda g: -g["hi"])
    hi, lo = swings(b)
    return {"trend": _trend(px_fut, e20, e50), "rsi": rsi(c), "atr": a, "e20": e20, "e50": e50,
            "bear": bear[:2], "bull": bull[:2], "gbear": gbear[:1], "gbull": gbull[:1],
            "swing_hi": [b[i]["h"] for i in hi[-8:]], "swing_lo": [b[i]["l"] for i in lo[-8:]],
            "last": b[-1]}


def _setup(side, tf, ob, a_entry, targets, bias, m5):
    """One setup at an order block. Entry at the zone edge, stop 0.25 ATR beyond it,
    target = nearest liquidity giving at least 2R."""
    if side == "SHORT":
        entry, stop = ob["lo"], ob["hi"] + 0.25 * a_entry
        tgt = next((v for v in sorted(targets, reverse=True) if v < entry and entry - v >= 2 * (stop - entry)), None)
        with_bias = bias == "bearish"
        m5_ok = m5["trend"] == "bearish"
    else:
        entry, stop = ob["hi"], ob["lo"] - 0.25 * a_entry
        tgt = next((v for v in sorted(targets) if v > entry and v - entry >= 2 * (entry - stop)), None)
        with_bias = bias == "bullish"
        m5_ok = m5["trend"] == "bullish"
    if tgt is None:
        return None
    return {"side": side, "tf": tf, "entry": entry, "stop": stop, "tgt": tgt, "ob": ob,
            "rr": abs(tgt - entry) / abs(entry - stop), "with_bias": with_bias, "m5_ok": m5_ok}


def analyse():
    d1, _ = bars("GC=F", "1y", "1d")
    h1, _ = bars("GC=F", "3mo", "1h")
    m15, _ = bars("GC=F", "1mo", "15m")
    m5, meta5 = bars("GC=F", "5d", "5m")
    fut = meta5.get("regularMarketPrice") or m5[-1]["c"]
    sp, sp_time = spot()
    shift = (sp - fut) if sp else 0.0
    px = sp if sp else fut

    h4 = resample(h1, 4)
    tf = {"1D": tf_summary(d1, fut), "4H": tf_summary(h4, fut), "15m": tf_summary(m15, fut), "5m": tf_summary(m5, fut)}
    tf["1D"]["e200"] = ema([x["c"] for x in d1], 200)[-1]

    # Higher-timeframe bias: 1D and 4H must agree
    t1, t4 = tf["1D"]["trend"], tf["4H"]["trend"]
    bias = t1 if t1 == t4 and t1 != "mixed" else "mixed"

    # Day levels (New York trading date)
    today_ny = dt.datetime.now(NY).date()
    done = [x for x in d1 if x["t"].astimezone(NY).date() < today_ny] or d1[:-1]
    pd = done[-1]
    wk = done[-5:]
    lv = {"pdh": pd["h"], "pdl": pd["l"], "pdc": pd["c"],
          "wkh": max(x["h"] for x in wk), "wkl": min(x["l"] for x in wk)}
    now = dt.datetime.now(UTC)
    asia = [x for x in m15 if x["t"].date() == now.date() and x["t"].hour < 7]
    lv["asia"] = (max(x["h"] for x in asia), min(x["l"] for x in asia)) if asia else None
    day_chg = (fut - pd["c"]) / pd["c"] * 100

    # Liquidity targets: day/week levels, 4H and 15m swings, opposite 4H zones
    above = [lv["pdh"], lv["wkh"]] + tf["4H"]["swing_hi"] + tf["15m"]["swing_hi"] + [o["lo"] for o in tf["4H"]["bear"]]
    below = [lv["pdl"], lv["wkl"]] + tf["4H"]["swing_lo"] + tf["15m"]["swing_lo"] + [o["hi"] for o in tf["4H"]["bull"]]

    # Setups: entry zones on 15m (fallback 4H), confirmation on 5m
    setups = []
    for side, key, targets in (("SHORT", "bear", below), ("LONG", "bull", above)):
        for tfn in ("15m", "4H"):
            zones = tf[tfn][key]
            if zones and abs(fut - (zones[0]["lo"] if side == "SHORT" else zones[0]["hi"])) <= 3 * tf["4H"]["atr"]:
                s = _setup(side, tfn, zones[0], tf[tfn]["atr"], targets, bias, tf["5m"])
                if s:
                    setups.append(s)
                    break
    setups.sort(key=lambda s: (not s["with_bias"], abs(fut - s["entry"])))

    return {"now": now, "px": px, "fut": fut, "shift": shift, "spot_ok": sp is not None, "spot_time": sp_time,
            "tf": tf, "bias": bias, "lv": lv, "day_chg": day_chg, "setups": setups[:2],
            "macro": {k: quote_change(s) for k, s in
                      [("DXY", "DX-Y.NYB"), ("US10Y", "^TNX"), ("Silver", "SI=F"), ("S&P fut", "ES=F"), ("VIX", "^VIX")]},
            "news": headlines(), "cal": calendar()}


# ---------------------------------------------------------------- formatting

def _p(v):
    return "%.2f" % v


def _ro(t):
    return t.astimezone(RO).strftime("%a %H:%M")


def size_lots(max_loss, stop_dist):
    """Largest lot size (in LOT_STEP steps) whose loss at the stop fits max_loss."""
    per_step = stop_dist * OZ_PER_LOT * LOT_STEP
    steps = math.floor(max_loss / per_step + 1e-9) if per_step > 0 else 0
    return round(steps * LOT_STEP, 3), per_step


def _zone(o, S):
    return "%s–%s" % (_p(S(o["lo"])), _p(S(o["hi"])))


def format_briefing(r, max_loss=None):
    S = lambda v: v + r["shift"]  # futures -> spot
    tf, lv = r["tf"], r["lv"]
    L = []
    L.append("**🥇 GOLD (XAUUSD), %s Romania**" % r["now"].astimezone(RO).strftime("%a %d %b %H:%M"))
    L.append("Price **$%s** (%s) · %+.2f%% vs prior close · bias (1D+4H): **%s**"
             % (_p(r["px"]), "spot" if r["spot_ok"] else "futures", r["day_chg"], r["bias"].upper()))

    # Multi-timeframe table
    L.append("```")
    L.append("TF   Trend    RSI  ATR    Resistance above   Support below")
    for k in TFS:
        t = tf[k]
        res = _zone(t["bear"][0], S) if t["bear"] else (("gap " + _zone(t["gbear"][0], S)) if t["gbear"] else "-")
        sup = _zone(t["bull"][0], S) if t["bull"] else (("gap " + _zone(t["gbull"][0], S)) if t["gbull"] else "-")
        L.append("%-4s %-8s %3.0f  %-6.1f %-18s %s" % (k, t["trend"], t["rsi"] or 0, t["atr"], res, sup))
    L.append("```")
    L.append("_1D/4H = direction, 15m = zones, 5m = entry timing. Zones are unmitigated order blocks (or gaps)._")

    # Levels
    lvl = ["PDH %s" % _p(S(lv["pdh"])), "PDL %s" % _p(S(lv["pdl"])), "5-day H/L %s / %s" % (_p(S(lv["wkh"])), _p(S(lv["wkl"]))),
           "1D EMA200 %s" % _p(S(tf["1D"]["e200"]))]
    if lv["asia"]:
        lvl.append("Asia %s–%s" % (_p(S(lv["asia"][1])), _p(S(lv["asia"][0]))))
    L.append("**Levels:** " + " · ".join(lvl))

    # Setups
    L.append("")
    if not r["setups"]:
        L.append("**Setups:** none meet the rules (no 15m/4H zone within reach with a 2R+ target). Waiting is a position.")
    else:
        L.append("**Setups (rules-based, not advice):**")
        for s in r["setups"]:
            risk = abs(s["entry"] - s["stop"])
            lots, per_step = size_lots(max_loss or 0, risk)
            grade = ("✅ with 1D+4H bias" if s["with_bias"] else "⚠️ against/without 1D+4H bias") + \
                    (" · 5m aligned" if s["m5_ok"] else " · 5m not aligned yet")
            L.append("**%s %s** at %s · SL %s · TP %s · %.1fR"
                     % ("🔴" if s["side"] == "SHORT" else "🟢", s["side"], _p(S(s["entry"])), _p(S(s["stop"])), _p(S(s["tgt"])), s["rr"]))
            L.append("   %s zone %s · %s" % (s["tf"], _zone(s["ob"], S), grade))
            trig = "below" if s["side"] == "SHORT" else "above"
            L.append("   Trigger: price tags the zone, then a **5m candle closes back %s %s**." % (trig, _p(S(s["entry"]))))
            sz = "   Risk $%.2f per %.3f lot ($%.2f per 0.01)" % (per_step, LOT_STEP, per_step * 0.01 / LOT_STEP)
            if max_loss:
                sz += (" → $%g max loss: **%.3f lot** (loss at SL $%.2f)" % (max_loss, lots, lots / LOT_STEP * per_step)
                       if lots >= LOT_STEP else " → doesn't fit $%g even at %.3f lot: skip" % (max_loss, LOT_STEP))
            L.append(sz)

    # Macro + calendar
    L.append("")
    m = r["macro"]
    parts = []
    for k in ("DXY", "US10Y", "Silver", "S&P fut", "VIX"):
        last, chg = m[k]
        if last is not None:
            parts.append("%s %s (%+.2f%%)" % (k, ("%.3f" % last) if k == "US10Y" else ("%.2f" % last), chg))
    L.append("**Macro:** " + " · ".join(parts))
    cal = r["cal"]
    if cal is None:
        L.append("**USD events:** unavailable.")
    elif not cal:
        L.append("**USD events:** none high/medium in the next 36h.")
    else:
        L.append("**USD events:** " + " · ".join("%s %s %s" % ("🔴" if imp == "High" else "🟠", _ro(w), t)
                                                 for w, imp, t, fc, pv in cal[:4]))
        if any(imp == "High" and w > r["now"] and w - r["now"] < dt.timedelta(hours=3) for w, imp, *_ in cal):
            L.append("⚠️ **High-impact USD data within 3h: no new entries 30 min either side.**")

    # News
    if r["news"]:
        L.append("**Headlines (leads, not facts):**")
        for when, title, link in r["news"][:4]:
            L.append("• %s %s" % (_ro(when) if when else "", title))

    if not max_loss:
        L.append("_Tip: `/gold max_loss:5` sizes each setup to your own max loss in USD._")
    L.append("_Levels: GC=F futures shifted %+.2f to spot; broker prices can differ by a few dollars. Sizing: 100 oz per lot, "
             "%.3f-lot steps (check your broker's minimum). Gold CFDs are leveraged: practise on a demo. "
             "Nothing was placed. Not financial advice._" % (r["shift"], LOT_STEP))
    return "\n".join(L)



def chunks(text, limit=1900):
    """Split for Discord's 2,000-character limit at line breaks, closing and reopening
    any ``` code block that a split would cut in half."""
    parts, cur, in_code = [], "", False
    for line in text.strip().split("\n"):
        extra = ("\n```" if in_code else "")
        if cur and len(cur) + len(line) + 1 + len(extra) > limit:
            parts.append(cur + extra)
            cur = "```" if in_code else ""
        cur = (cur + "\n" + line) if cur else line
        if line.strip().startswith("```"):
            in_code = not in_code
    if cur:
        parts.append(cur)
    return parts


_cache = {"t": 0.0, "r": None}


def briefing(max_loss=None, max_age=60):
    """Briefing text. Reuses data fetched in the last max_age seconds, so several people asking at once
    don't hammer the free data sources."""
    if _cache["r"] is None or time.time() - _cache["t"] > max_age:
        _cache["r"], _cache["t"] = analyse(), time.time()
    return format_briefing(_cache["r"], max_loss)


def post_webhook(url, text):
    for p in chunks(text):
        req = urllib.request.Request(url, data=json.dumps({"content": p, "username": "Gold Briefing"}).encode(),
                                     headers={"Content-Type": "application/json", **UA})
        urllib.request.urlopen(req, timeout=20)


if __name__ == "__main__":
    ml = float(sys.argv[sys.argv.index("--max-loss") + 1]) if "--max-loss" in sys.argv else None
    txt = briefing(ml)
    print(txt)
    if "--webhook" in sys.argv:
        post_webhook(sys.argv[sys.argv.index("--webhook") + 1], txt)
        print("\n(posted to Discord)")
