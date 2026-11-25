"""Gold (XAUUSD) briefing: market, macro, news, calendar, levels, order blocks, setups.

Standard-library Python only. Data is free and unofficial:
  - spot price: api.gold-api.com (XAU)
  - bars: Yahoo Finance gold futures GC=F (1h and daily), shifted to spot by the
    live futures-spot gap so every level reads in XAUUSD terms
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
# 0.01 lot = 1 oz and a $1 move = $1 per 0.01 lot. Check your broker's spec.
OZ_PER_LOT = 100.0
MIN_LOT = 0.01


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
         "(nyse", "(nasdaq", "tsx:", "asx:")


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

def analyse():
    h1, m1 = bars("GC=F", "1mo", "1h")
    d1, _ = bars("GC=F", "1y", "1d")
    fut = m1.get("regularMarketPrice") or h1[-1]["c"]
    sp, sp_time = spot()
    shift = (sp - fut) if sp else 0.0
    px = sp if sp else fut

    def S(v):  # futures -> spot
        return v + shift

    a1 = atr(h1)
    ad = atr(d1)
    c1 = [x["c"] for x in h1]
    cd = [x["c"] for x in d1]
    e20h, e50h = ema(c1, 20)[-1], ema(c1, 50)[-1]
    e20d, e50d, e200d = ema(cd, 20)[-1], ema(cd, 50)[-1], ema(cd, 200)[-1]
    r1, rd = rsi(c1), rsi(cd)

    def bias_of(p, a, b_):
        if p > a > b_:
            return "bullish"
        if p < a < b_:
            return "bearish"
        return "mixed"

    bias_d = bias_of(fut, e20d, e50d)
    bias_h = bias_of(fut, e20h, e50h)

    # day levels (by New York trading date of the daily bars)
    today_ny = dt.datetime.now(NY).date()
    done = [x for x in d1 if x["t"].astimezone(NY).date() < today_ny] or d1[:-1]
    pd = done[-1]
    wk = done[-5:]
    pdh, pdl, pdc = pd["h"], pd["l"], pd["c"]
    wkh, wkl = max(x["h"] for x in wk), min(x["l"] for x in wk)
    # Asian session today: 00:00-07:00 UTC
    now = dt.datetime.now(UTC)
    asia = [x for x in h1 if x["t"].date() == now.date() and x["t"].hour < 7]
    asia_hl = (max(x["h"] for x in asia), min(x["l"] for x in asia)) if asia else None
    day_chg = (fut - pdc) / pdc * 100

    hi_idx, lo_idx = swings(h1)
    swing_hi = [h1[i]["h"] for i in hi_idx[-6:]]
    swing_lo = [h1[i]["l"] for i in lo_idx[-6:]]

    obs = order_blocks(h1, a1)
    gaps = fvgs(h1)
    bull_obs = sorted([o for o in obs if o["type"] == "bull" and o["hi"] < fut], key=lambda o: -o["hi"])[:2]
    bear_obs = sorted([o for o in obs if o["type"] == "bear" and o["lo"] > fut], key=lambda o: o["lo"])[:2]
    bull_gap = sorted([g for g in gaps if g["type"] == "bull" and g["hi"] < fut], key=lambda g: -g["hi"])[:1]
    bear_gap = sorted([g for g in gaps if g["type"] == "bear" and g["lo"] > fut], key=lambda g: g["lo"])[:1]

    liq_above = sorted([v for v in [pdh, wkh] + swing_hi if v > fut])
    liq_below = sorted([v for v in [pdl, wkl] + swing_lo if v < fut], reverse=True)

    setups = []
    if bull_obs:
        ob = bull_obs[0]
        entry, stop = ob["hi"], ob["lo"] - 0.25 * a1
        tgt = next((v for v in liq_above if v - entry >= 1.5 * (entry - stop)), None)
        if tgt:
            setups.append(("LONG", entry, stop, tgt, ob, bias_d == "bullish" or bias_h == "bullish"))
    if bear_obs:
        ob = bear_obs[0]
        entry, stop = ob["lo"], ob["hi"] + 0.25 * a1
        tgt = next((v for v in reversed(sorted(liq_below)) if entry - v >= 1.5 * (stop - entry)), None)
        if tgt is None:
            tgt = next((v for v in liq_below if entry - v >= 1.5 * (stop - entry)), None)
        if tgt:
            setups.append(("SHORT", entry, stop, tgt, ob, bias_d == "bearish" or bias_h == "bearish"))
    setups.sort(key=lambda s: not s[5])  # with-trend first

    return {
        "now": now, "px": px, "fut": fut, "shift": shift, "spot_ok": sp is not None, "spot_time": sp_time,
        "S": S, "a1": a1, "ad": ad, "day_chg": day_chg,
        "e20h": e20h, "e50h": e50h, "e20d": e20d, "e50d": e50d, "e200d": e200d, "r1": r1, "rd": rd,
        "bias_d": bias_d, "bias_h": bias_h,
        "pdh": pdh, "pdl": pdl, "pdc": pdc, "wkh": wkh, "wkl": wkl, "asia": asia_hl,
        "bull_obs": bull_obs, "bear_obs": bear_obs, "bull_gap": bull_gap, "bear_gap": bear_gap,
        "liq_above": liq_above[:2], "liq_below": liq_below[:2], "setups": setups[:2],
        "macro": {k: quote_change(s) for k, s in
                  [("DXY", "DX-Y.NYB"), ("US10Y", "^TNX"), ("Silver", "SI=F"), ("S&P fut", "ES=F"), ("VIX", "^VIX")]},
        "news": headlines(), "cal": calendar(),
    }


# ---------------------------------------------------------------- formatting

def _p(v):
    return "%.2f" % v


def _ro(t):
    return t.astimezone(RO).strftime("%a %H:%M")


def size_lots(max_loss, stop_dist):
    """Largest lot size (in MIN_LOT steps) whose loss at the stop fits max_loss. 0 if even MIN_LOT does not."""
    per_min_lot = stop_dist * OZ_PER_LOT * MIN_LOT
    steps = math.floor(max_loss / per_min_lot + 1e-9) if per_min_lot > 0 else 0
    return round(steps * MIN_LOT, 2), per_min_lot


def format_briefing(r, max_loss=None):
    S = r["S"]
    lines = []
    lines.append("**🥇 GOLD (XAUUSD) briefing, %s Romania**" % r["now"].astimezone(RO).strftime("%a %d %b %H:%M"))
    src = "spot" if r["spot_ok"] else "futures (spot unavailable)"
    lines.append("Price **$%s** (%s) · today %+.2f%% vs prior close · 1h ATR $%.1f · daily ATR $%.1f"
                 % (_p(r["px"]), src, r["day_chg"], r["a1"], r["ad"]))
    lines.append("Trend: daily **%s** (EMA20 %s / EMA50 %s / EMA200 %s, RSI %.0f) · 1h **%s** (RSI %.0f)"
                 % (r["bias_d"], _p(S(r["e20d"])), _p(S(r["e50d"])), _p(S(r["e200d"])), r["rd"] or 0,
                    r["bias_h"], r["r1"] or 0))

    # macro
    m = r["macro"]
    parts = []
    for k in ("DXY", "US10Y", "Silver", "S&P fut", "VIX"):
        last, chg = m[k]
        if last is not None:
            parts.append("%s %s (%+.2f%%)" % (k, ("%.3f" % last) if k == "US10Y" else ("%.2f" % last), chg))
    lines.append("")
    lines.append("**Macro:** " + " · ".join(parts))
    dxy = m["DXY"][1]
    if dxy is not None:
        lines.append("_Gold usually moves against the dollar and real yields: DXY %s today._"
                     % ("up, a headwind" if dxy > 0.1 else "down, a tailwind" if dxy < -0.1 else "flat"))

    # calendar
    lines.append("")
    cal = r["cal"]
    if cal is None:
        lines.append("**Calendar:** unavailable right now.")
    elif not cal:
        lines.append("**Calendar:** no USD high/medium-impact events in the next 36h.")
    else:
        lines.append("**USD events (next 36h, Romania time):**")
        for when, imp, title, fc, prev in cal[:6]:
            tag = "🔴" if imp == "High" else "🟠"
            extra = (" (f %s, p %s)" % (fc, prev)) if fc or prev else ""
            past = " ✓ out" if when < r["now"] else ""
            lines.append("%s %s %s%s%s" % (tag, _ro(when), title, extra, past))
        if any(imp == "High" and when > r["now"] and when - r["now"] < dt.timedelta(hours=3) for when, imp, *_ in cal):
            lines.append("⚠️ **High-impact USD data within 3h: avoid new entries 30 min before and after.**")

    # levels
    lines.append("")
    lines.append("**Key levels (spot):**")
    lvl = ["PDH %s" % _p(S(r["pdh"])), "PDL %s" % _p(S(r["pdl"])), "PDC %s" % _p(S(r["pdc"])),
           "5-day high %s" % _p(S(r["wkh"])), "5-day low %s" % _p(S(r["wkl"]))]
    if r["asia"]:
        lvl.append("Asia range %s–%s" % (_p(S(r["asia"][1])), _p(S(r["asia"][0]))))
    lines.append(" · ".join(lvl))

    # zones
    lines.append("")
    lines.append("**Order blocks & gaps (1h, unmitigated):**")
    zl = []
    for o in r["bear_obs"]:
        zl.append("🟥 Bearish OB %s–%s%s" % (_p(S(o["lo"])), _p(S(o["hi"])), " (tested)" if o["tested"] else ""))
    for g in r["bear_gap"]:
        zl.append("▫️ Bearish FVG %s–%s" % (_p(S(g["lo"])), _p(S(g["hi"]))))
    zl.append("➡️ price %s" % _p(r["px"]))
    for g in r["bull_gap"]:
        zl.append("▫️ Bullish FVG %s–%s" % (_p(S(g["lo"])), _p(S(g["hi"]))))
    for o in r["bull_obs"]:
        zl.append("🟩 Bullish OB %s–%s%s" % (_p(S(o["lo"])), _p(S(o["hi"])), " (tested)" if o["tested"] else ""))
    lines += zl

    # setups
    lines.append("")
    if not r["setups"]:
        lines.append("**Setups:** none meet the rules right now (no unmitigated OB with a 1.5R+ target). Waiting is a position.")
    else:
        lines.append("**Setups (limit orders at the zone; rules-based, not advice):**")
        for side, entry, stop, tgt, ob, with_trend in r["setups"]:
            risk = abs(entry - stop)
            rr = abs(tgt - entry) / risk
            dist = abs(r["px"] - S(entry))
            lots, per_min_lot = size_lots(max_loss or 0, risk)
            lines.append("**%s %s** at %s · SL %s · TP %s · %.1fR · %s"
                         % ("🟢" if side == "LONG" else "🔴", side, _p(S(entry)), _p(S(stop)), _p(S(tgt)), rr,
                            "with trend" if with_trend else "counter-trend (lower quality)"))
            sizing = "Risk $%.2f per %.2f lot" % (per_min_lot, MIN_LOT)
            if max_loss:
                sizing += (" → for a $%g max loss: **%.2f lot** (loss at SL $%.2f)" % (max_loss, lots, lots / MIN_LOT * per_min_lot)
                           if lots >= MIN_LOT else " → doesn't fit a $%g max loss even at %.2f lot: skip" % (max_loss, MIN_LOT))
            lines.append("   Zone: %s OB %s–%s, %.1f ATR away. %s"
                         % (ob["type"], _p(S(ob["lo"])), _p(S(ob["hi"])), dist / r["a1"], sizing))
        lines.append("_Only take a setup if price reaches the zone and reacts; cancel it if price closes through the zone first._")

    # news
    lines.append("")
    if r["news"]:
        lines.append("**Headlines (Yahoo, last 24h; leads, not facts):**")
        for when, title, link in r["news"][:5]:
            lines.append("• %s %s" % (_ro(when) if when else "", title))
    else:
        lines.append("**Headlines:** none in the last 24h (or feed unavailable).")

    lines.append("")
    if not max_loss:
        lines.append("_Tip: `/gold max_loss:25` sizes each setup to your own max loss in USD._")
    lines.append("_Levels from GC=F futures shifted by %+.2f to spot; your broker's price can differ by a few dollars. "
                 "Sizing assumes 100 oz per lot (0.01 lot = 1 oz); check your broker. Gold CFDs are leveraged: "
                 "practise on a demo first. Nothing was placed. Not financial advice._" % r["shift"])
    return "\n".join(lines)


def chunks(text, limit=1900):
    parts = []
    t = text.strip()
    while t:
        cut = t[:limit]
        if len(t) > limit and "\n" in cut:
            cut = cut[:cut.rfind("\n")]
        parts.append(cut)
        t = t[len(cut):].lstrip("\n")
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
