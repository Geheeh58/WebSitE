"""Discord embeds for /market (day-trading snapshot + analysis), within Discord's limits:
title <= 256, description <= 4096, field value <= 1024, <= 25 fields, <= 6000 characters
per message across all embeds, <= 10 embeds per message."""
import discord

import market as M

GREEN, RED, GREY = 0x2ECC71, 0xE74C3C, 0x95A5A6
STATE_LABEL = {
    "REGULAR": "🟢 Market open",
    "PRE": "🌅 Pre-market: showing the last regular-session close",
    "PREPRE": "🌙 Market closed: showing the last close",
    "POST": "🌆 After hours: showing the regular-session close",
    "POSTPOST": "🌙 Market closed: showing the last close",
    "CLOSED": "🌙 Market closed: showing the last close",
}


def _cut(s, n):
    s = s or ""
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _pct(v, d=2):
    return "n/a" if v is None else ("%+." + str(d) + "f%%") % v


def _money(v):
    if v is None:
        return "n/a"
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(v) >= div:
            return "$%.2f%s" % (v / div, suf)
    return "$%.0f" % v


def _vol(v):
    if not v:
        return "n/a"
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if v >= div:
            return "%.2f%s" % (v / div, suf)
    return str(int(v))


def _vs(price, ma):
    if ma is None:
        return "n/a (not enough history)"
    return "%.2f · price %s (%+.1f%%)" % (ma, "**above**" if price >= ma else "**below**", (price / ma - 1) * 100)


def _footer(r, extra=""):
    src = "Source: %s%s" % (M.SOURCE, " (cached)" if r.get("cached") else "")
    return _cut("%s%s · %s" % (src, extra, M.DISCLAIMER), 2048)


def _state_line(state, when):
    label = STATE_LABEL.get(state, "Market status unknown")
    return "%s · last trade %s ET" % (label, when.astimezone(M.NY).strftime("%a %d %b %H:%M"))


def _context_fields(e, r):
    """Macro + headlines (extended depth)."""
    m = r.get("macro")
    if m:
        bits = []
        if m.get("VIX"):
            v, ch = m["VIX"]
            mood = "calm" if v < 16 else "nervous" if v < 25 else "stressed"
            bits.append("VIX **%.2f** (%+.2f, %s)" % (v, ch, mood))
        if m.get("US10Y"):
            y, ch = m["US10Y"]
            bits.append("US 10Y **%.3f%%** (%+.3f)" % (y, ch))
        ev = m.get("events")
        if ev is None:
            bits.append("Calendar unavailable")
        elif ev:
            bits.append("**USD high-impact this week:**\n" + "\n".join(
                "• <t:%d:f> %s%s" % (int(w.timestamp()), t, (" (f %s, p %s)" % (f, p)) if f or p else "") for w, t, f, p in ev[:5]))
        else:
            bits.append("No USD high-impact events left this week.")
        e.add_field(name="Macro", value=_cut("\n".join(bits), 1024), inline=False)
    news = r.get("news") or []
    if news:
        lines = ["• %s[%s](%s)" % ("<t:%d:R> " % int(h["when"].timestamp()) if h["when"] else "",
                                   _cut(h["title"], 110).replace("[", "(").replace("]", ")"), h["link"]) for h in news[:6]]
        val = ""
        for ln in lines:  # whole lines only, never cut a link in half
            if len(val) + len(ln) + 1 > 1024:
                break
            val += ("\n" if val else "") + ln
        e.add_field(name="Headlines (Yahoo Finance, 72h, leads not facts)", value=val, inline=False)


def _session_line(i):
    """Session status and clock for day trading."""
    if not i:
        return ""
    now = i["now"]
    loc = lambda t: "<t:%d:t>" % int(t.timestamp())  # each viewer's local time
    early = " · ⚠️ early close" if i["early_close"] else ""
    if i["live"]:
        left = int((i["close_at"] - now).total_seconds() // 60)
        mins = int((now - i["start_at"]).total_seconds() // 60)
        phase = ("opening range forming (until 9:45 ET), no entries yet" if mins < M.OR_MINUTES else
                 "past flat-by: close day trades" if now >= i["flat_by"] else
                 "power hour" if left <= 60 else "session open")
        return "🟢 %s · %d min to close (%s ET, %s your time)%s" % (phase, left, i["close_at"].strftime("%H:%M"), loc(i["close_at"]), early)
    if i["state"] == "PRE":
        return "🌅 Pre-market · opens %s ET (%s your time) · levels below are from the last session%s" % (
            i["start_at"].strftime("%H:%M"), loc(i["start_at"]), early)
    return "🌙 Market closed · showing the session of %s · use these levels to plan the next session" % i["session_date"].strftime("%a %d %b")


def _lv(v):
    return "–" if v is None else "%.2f" % v


def _levels_text(i, price):
    """Key intraday levels, sorted top to bottom around the current price."""
    pts = [("Pre-market high", i["pmh"]), ("Pre-market low", i["pml"]), ("Prev. day high", i["pdh"]),
           ("Prev. day low", i["pdl"]), ("Prev. close", i["prev_close"]), ("Opening-range high", i["orh"]),
           ("Opening-range low", i["orl"]), ("VWAP", i["vwap"]), ("High of day", i["hod"]), ("Low of day", i["lod"])]
    pts = sorted([(n, v) for n, v in pts if v is not None], key=lambda x: -x[1])
    lines, placed = [], False
    for n, v in pts:
        if not placed and v < price:
            lines.append("➡️ **%.2f price**" % price)
            placed = True
        lines.append("%.2f %s" % (v, n))
    if not placed:
        lines.append("➡️ **%.2f price**" % price)
    return "\n".join(lines)


def _setup_lines(setups):
    out = []
    for s in setups:
        size = ""
        if "shares" in s:
            size = (" · **%d sh** (≈$%.2f at stop)" % (s["shares"], s["loss"])) if s["shares"] else " · doesn't fit your max loss"
        out.append("%s **ORB %s** %.2f · SL %.2f · TP %.2f (2R) · risk %.2f/sh%s\n   _%s_" % (
            "🟢" if s["side"] == "LONG" else "🔴", s["side"], s["entry"], s["stop"], s["target"], s["risk"], size, s["status"]))
    return "\n".join(out)


def ticker_embed(r, max_loss=None):
    d, i = r["data"], r.get("intra")
    price = i["price"] if i else d["price"]
    chg = i["chg_pct"] if i and i["chg_pct"] is not None else d["chg_pct"]
    color = GREEN if chg >= 0 else RED
    gap = (" · gap %s" % _pct(i["gap_pct"])) if i and i["gap_pct"] is not None else ""
    e = discord.Embed(title=_cut("%s · %s" % (d["ticker"], d["name"]), 256),
                      url="https://finance.yahoo.com/quote/%s" % d["ticker"],
                      description="**%.2f %s**  %s today%s\n%s" % (price, d["currency"], _pct(chg), gap,
                                                                  _session_line(i) or _state_line(d["market_state"], d["market_time"])),
                      color=color, timestamp=r["fetched"])
    if i:
        vw = ""
        if i["vwap"]:
            vw = "VWAP %.2f · price **%s** (%s)" % (i["vwap"], "above" if price >= i["vwap"] else "below", _pct((price / i["vwap"] - 1) * 100))
        rng = (i["hod"] - i["lod"]) if i["hod"] is not None else None
        used = ("%.0f%% of daily ATR (%.2f) used" % (rng / d["atr_d"] * 100, d["atr_d"])) if rng and d.get("atr_d") else ""
        e.add_field(name="Today", value="\n".join(x for x in [
            "Open %s · High %s · Low %s" % (_lv(i["open"]), _lv(i["hod"]), _lv(i["lod"])), vw, used] if x), inline=False)
        if i["or_complete"]:
            ev = sorted([(t["time"], w) for t, w in ((i["trig_long"], "up"), (i["trig_short"], "down")) if t])
            st = ["broke **%s** %s ET" % (w, tm) for tm, w in ev]
            e.add_field(name="Opening range (9:30–9:45 ET)", value="%s – %s (mid %.2f)\n%s" % (
                _lv(i["orl"]), _lv(i["orh"]), (i["orh"] + i["orl"]) / 2, ", then ".join(st) if st else "inside the range, no breakout yet"), inline=True)
        rv = i["rvol"]
        rv_txt = ("%.2f× normal for this time%s" % (rv, " 🔥" if rv >= 1.5 else " (thin)" if rv < 0.7 else "")) if rv else "n/a"
        e.add_field(name="Volume & volatility", value="RVOL %s\n5m ATR %s · daily ATR %s" % (rv_txt, _lv(i["atr5"]), _lv(d.get("atr_d"))), inline=True)
        e.add_field(name="Key levels", value=_cut(_levels_text(i, price), 1024), inline=False)
        setups = M.orb_setups(i, max_loss)
        if setups:
            e.add_field(name="Opening-range breakout plans (rules, not advice)", value=_cut(_setup_lines(setups), 1024), inline=False)
    trend = "Price %s 50-day (%s), %s 200-day (%s) · RSI(14) %s · 1M %s" % (
        "above" if d["ma50"] and d["price"] >= d["ma50"] else "below", _lv(d["ma50"]),
        "above" if d["ma200"] and d["price"] >= d["ma200"] else "below", _lv(d["ma200"]),
        "%.0f" % d["rsi"] if d["rsi"] is not None else "n/a", _pct(d["r1m"], 1))
    e.add_field(name="Daily context", value=trend, inline=False)
    ht = r.get("holdings_today") or {}
    if ht:
        e.add_field(name="Top holdings today", value=" · ".join("%s %s" % (s, _pct(v, 1)) for s, v in sorted(ht.items(), key=lambda x: -x[1])), inline=False)
    if d.get("fund_note"):
        r["notes"].append(d["fund_note"])
    _context_fields(e, r)
    e.set_footer(text=_footer(r))
    return e


def overview_embed(r, max_loss=None):
    rows = r["data"]["rows"]
    spy = r["data"]["spy"]
    color = GREEN if spy and (spy["chg_pct"] or 0) >= 0 else RED if spy else GREY

    def line(x):
        if x.get("error"):
            return "%-5s no data" % x["ticker"]
        orb = ("↑" if x.get("trig_long") else "") + ("↓" if x.get("trig_short") else "") or "–"
        rv = ("%.1f" % x["rvol"]) if x.get("rvol") else " –"
        return "%-5s %7s %7s %7s %-3s %4s" % (x["ticker"], _pct(x["chg_pct"]), _pct(x.get("vs_vwap"), 1),
                                              _pct(x.get("rs_today"), 1) if x["ticker"] != "SPY" else "   —", orb, rv)

    broad = [x for x in rows if x["ticker"] in M.BROAD]
    sect = sorted([x for x in rows if x["ticker"] in M.SECTORS], key=lambda x: -(x.get("rs_today") if x.get("rs_today") is not None else -999))
    head = "%-5s %7s %7s %7s %-3s %4s" % ("ETF", "Today", "vsVWAP", "vsSPY", "ORB", "RVOL")
    desc = "%s\n```\n%s\n%s\n\nSECTORS (strongest vs SPY today first)\n%s\n```\n_ORB ↑/↓ = 5m close above/below the 9:30–9:45 range. RVOL = volume vs normal for this time._" % (
        _session_line(spy) if spy else "", head, "\n".join(line(x) for x in broad),
        "\n".join("%s %s" % (line(x), M.SECTORS[x["ticker"]][:11]) for x in sect))
    e = discord.Embed(title="US market: day-trading overview", description=_cut(desc, 4096), color=color, timestamp=r["fetched"])
    ok = [x for x in sect if not x.get("error")]
    if ok:
        e.add_field(name="Strongest vs SPY today", value="\n".join("%s %s (%s)" % (x["ticker"], M.SECTORS[x["ticker"]], _pct(x["rs_today"], 1)) for x in ok[:3]), inline=True)
        e.add_field(name="Weakest vs SPY today", value="\n".join("%s %s (%s)" % (x["ticker"], M.SECTORS[x["ticker"]], _pct(x["rs_today"], 1)) for x in ok[-3:][::-1]), inline=True)
        above = sum(1 for x in ok if x.get("vs_vwap") is not None and x["vs_vwap"] >= 0)
        longs = sum(1 for x in ok if x.get("trig_long"))
        shorts = sum(1 for x in ok if x.get("trig_short"))
        e.add_field(name="Breadth", value="%d/11 sectors above VWAP\nORB: %d broke up, %d broke down" % (above, longs, shorts), inline=True)
    pm = [x for x in ok if x.get("pre_now")]
    if pm:
        pm.sort(key=lambda x: -x["pre_now"]["gap_pct"])
        spy_pm = spy.get("pre_now") if spy else None
        head_pm = ("SPY pre-market %s (%.2f)\n" % (_pct(spy_pm["gap_pct"]), spy_pm["price"])) if spy_pm else ""
        e.add_field(name="Pre-market gaps (before the bell)", value=_cut(head_pm + "Up most: " + ", ".join(
            "%s %s" % (x["ticker"], _pct(x["pre_now"]["gap_pct"])) for x in pm[:3]) + "\nDown most: " + ", ".join(
            "%s %s" % (x["ticker"], _pct(x["pre_now"]["gap_pct"])) for x in pm[-3:][::-1]), 1024), inline=False)
    if spy:
        e.add_field(name="SPY key levels", value=_cut(_levels_text(spy, spy["price"]), 1024), inline=True)
        setups = M.orb_setups(spy, max_loss)
        if setups:
            e.add_field(name="SPY opening-range plans (rules, not advice)", value=_cut(_setup_lines(setups), 1024), inline=False)
    _context_fields(e, r)
    e.set_footer(text=_footer(r))
    return e


def brief_embeds(r, text, model, color):
    """The AI brief, split cleanly across embeds at paragraph boundaries if longer than 4096."""
    parts, cur = [], ""
    for para in text.split("\n"):
        if len(cur) + len(para) + 1 > 4000:
            parts.append(cur)
            cur = ""
        cur = (cur + "\n" + para) if cur else para
    if cur:
        parts.append(cur)
    subject = "US market" if r["mode"] == "overview" else r["key"]
    title = ("Research brief · %s" if model else "Automated read · %s") % subject
    by = ("AI analysis by %s with web search + the data above" % model) if model else \
         "Rules-based read of the data above (no AI, no invented causes)"
    out = []
    for i, p in enumerate(parts):
        e = discord.Embed(title=title + (" (cont.)" if i else ""), description=_cut(p, 4096), color=color, timestamp=r["fetched"])
        if i == len(parts) - 1:
            e.set_footer(text=_cut("%s · %s" % (by, M.DISCLAIMER), 2048))
        out.append(e)
    return out


def top3_embed(r, max_loss=None):
    """Final embed: the best 3 long day-trade setups across the 16 ETFs, by fixed rules."""
    rows = r.get("universe")
    if not rows:
        return None
    picks, skipped = M.top_picks(rows, 3, max_loss)
    spy = next((x for x in rows if x["ticker"] == "SPY" and not x.get("error")), None)
    live = bool(spy and spy.get("live"))
    pre = bool(spy and spy.get("state") == "PRE")
    when = ("right now" if live else
            "from yesterday's session: today's ranking needs the 9:30–9:45 opening range, so treat these as names to watch at the open" if pre
            else "from the last session (for review; refreshes live when the market is open)")
    e = discord.Embed(title="🏆 Top 3 for today: long day-trade setups", color=GREEN if picks else GREY, timestamp=r["fetched"])
    lines = ["Best setups %s, ranked by fixed rules across SPY, QQQ, DIA, IWM, VTI and the 11 sector ETFs." % when, ""]
    if spy and spy.get("vwap") and spy["price"] < spy["vwap"]:
        lines.append("⚠️ **SPY is below its VWAP**: the broad market is weak today; longs are swimming against the tide.\n")
    for k, p in enumerate(picks, 1):
        how = ("breakout confirmed %s ET%s" % (p["trig_time"], ", **extended**: better to wait for a pullback toward VWAP" if p["extended"] else "")
               if p["triggered"] else "**not triggered yet**: enter only on a 5m close above %.2f" % p["entry"])
        size = ""
        if "shares" in p:
            size = ("\n   Size for $%g max loss: **%d sh** (≈$%.2f at the stop, ≈$%.0f position)" % (max_loss, p["shares"], p["loss"], p["shares"] * p["entry"])
                    if p["shares"] else "\n   Doesn't fit a $%g max loss (risk %.2f/sh)" % (max_loss, p["risk"]))
        lines.append("**%d. %s**%s · score %.1f\n   %s **%.2f** · SL **%.2f** (range mid) · TP **%.2f** (2R) · risk %.2f/sh%s\n   _%s · today %s · vs SPY %s · %s VWAP · RVOL %s_" % (
            k, p["ticker"], (" %s" % p["name"]) if p["name"] else "", p["score"],
            ("Buy now ≈" if live else "Entry was ≈") if p["triggered"] else ("Buy stop" if live else "Buy-stop level"), p["entry"], p["stop"], p["target"], p["risk"], size,
            how, _pct(p["chg_pct"]), _pct(p["rs_today"], 1), _pct(p["vs_vwap"], 1) + " vs", ("%.2f×" % p["rvol"]) if p["rvol"] else "n/a"))
    if not picks:
        lines.append("**No ETF passes the rules right now. No clear edge: skipping is a valid trade.**")
    elif len(picks) < 3:
        lines.append("_Only %d passed the rules; no filler picks._" % len(picks))
    if skipped:
        common = {}
        for t, why in skipped.items():
            common.setdefault(why, []).append(t)
        lines.append("\n_Filtered out: " + "; ".join("%s (%s)" % (why, ", ".join(ts[:6])) for why, ts in common.items()) + "._")
    lines.append("\n_Rules: above VWAP + opening-range breakout up (or within reach of it) that hasn't failed; ranked by strength vs SPY, distance above VWAP, volume, freshness. Stop at the range midpoint, target 2R, flat before the close. Free data can lag ~1 min: check the price in your broker first._")
    e.description = _cut("\n".join(lines), 4096)
    e.set_footer(text=_cut("Rules-based ranking, not a recommendation or guarantee · Source: %s · %s" % (M.SOURCE, M.DISCLAIMER), 2048))
    return e


def notes_field(e, notes):
    if notes:
        e.add_field(name="⚠️ Missing / notes", value=_cut("\n".join("• " + n for n in notes), 1024), inline=False)


def group(embeds):
    """Pack embeds into messages: <= 10 embeds and <= 6000 characters each."""
    msgs, cur, size = [], [], 0
    for e in embeds:
        n = len(e)  # discord.py: total characters counted against the 6000 limit
        if cur and (size + n > 6000 or len(cur) == 10):
            msgs.append(cur)
            cur, size = [], 0
        cur.append(e)
        size += n
    if cur:
        msgs.append(cur)
    return msgs
