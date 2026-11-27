"""Discord embeds for /market (data snapshot + research brief), within Discord's limits:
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


def ticker_embed(r):
    d = r["data"]
    color = GREEN if d["chg_pct"] >= 0 else RED
    e = discord.Embed(
        title=_cut("%s · %s" % (d["ticker"], d["name"]), 256),
        url="https://finance.yahoo.com/quote/%s" % d["ticker"],
        description="**%.2f %s**  %+.2f (%s)\n%s" % (d["price"], d["currency"], d["chg"], _pct(d["chg_pct"]),
                                                    _state_line(d["market_state"], d["market_time"])),
        color=color, timestamp=r["fetched"])
    off_hi = (d["price"] / d["hi52"] - 1) * 100 if d["hi52"] else None
    e.add_field(name="52-week range", value="%.2f – %.2f\n%s from high" % (d["lo52"], d["hi52"], _pct(off_hi, 1)), inline=True)
    e.add_field(name="Returns", value="YTD %s\n1M %s\n3M %s\n1Y %s" % (_pct(d["ytd"]), _pct(d["r1m"]), _pct(d["r3m"]), _pct(d["r1y"])), inline=True)
    ratio = (d["vol"] / d["avg_vol"]) if d["avg_vol"] else None
    e.add_field(name="Volume", value="%s vs avg %s\n%s" % (_vol(d["vol"]), _vol(d["avg_vol"]), ("%.2f× average" % ratio) if ratio else ""), inline=True)
    r14 = d["rsi"]
    rsi_read = "n/a" if r14 is None else "%.0f (%s)" % (r14, "overbought" if r14 >= 70 else "oversold" if r14 <= 30 else "neutral")
    e.add_field(name="Technicals", value="50-day MA: %s\n200-day MA: %s\nRSI(14): %s" % (_vs(d["price"], d["ma50"]), _vs(d["price"], d["ma200"]), rsi_read), inline=False)
    if d["expense_ratio"] is not None or d["aum"]:
        e.add_field(name="Fund", value="Expense ratio %s\nAUM %s" % (("%.2f%%" % (d["expense_ratio"] * 100)) if d["expense_ratio"] is not None else "n/a", _money(d["aum"])), inline=True)
    if d["holdings"]:
        e.add_field(name="Top 10 holdings", value=_cut("\n".join("%s %s" % (s or n, ("%.1f%%" % (p * 100)) if p else "") for s, n, p in d["holdings"]), 1024), inline=True)
    if d["sectors"]:
        e.add_field(name="Sector weights", value=_cut("\n".join("%s %.1f%%" % (k.replace("_", " ").title(), w * 100) for k, w in d["sectors"][:8]), 1024), inline=True)
    if d.get("fund_note"):
        r["notes"].append(d["fund_note"])
    _context_fields(e, r)
    e.set_footer(text=_footer(r))
    return e


def overview_embed(r):
    rows = r["data"]["rows"]
    spy = r["data"]["spy"]
    color = GREEN if spy and spy["chg_pct"] >= 0 else RED if spy else GREY

    def line(x):
        if x.get("error"):
            return "%-5s no data" % x["ticker"]
        ma = ("↑" if x["ma50"] and x["price"] >= x["ma50"] else "↓") + ("↑" if x["ma200"] and x["price"] >= x["ma200"] else "↓")
        return "%-5s %8.2f %7s %7s %7s  %s" % (x["ticker"], x["price"], _pct(x["chg_pct"]), _pct(x["r1m"], 1),
                                               _pct(x.get("rs1m"), 1) if x["ticker"] != "SPY" else "   —", ma)

    broad = [x for x in rows if x["ticker"] in M.BROAD]
    sect = sorted([x for x in rows if x["ticker"] in M.SECTORS], key=lambda x: -(x.get("rs1m") or -999))
    head = "%-5s %8s %7s %7s %7s  %s" % ("ETF", "Price", "1D", "1M", "vsSPY", "MA")
    desc = "%s\n```\n%s\n%s\n\nSECTORS (by 1M strength vs SPY)\n%s\n```\n_MA: ↑/↓ = price above/below the 50-day, then the 200-day average._" % (
        _state_line(r["data"]["market_state"] or "", r["fetched"]), head, "\n".join(line(x) for x in broad),
        "\n".join("%s %s" % (line(x), M.SECTORS[x["ticker"]][:11]) for x in sect))
    e = discord.Embed(title="US market overview", description=_cut(desc, 4096), color=color, timestamp=r["fetched"])
    ok = [x for x in sect if not x.get("error")]
    if ok:
        e.add_field(name="1M leaders vs SPY", value="\n".join("%s %s (%s)" % (x["ticker"], M.SECTORS[x["ticker"]], _pct(x["rs1m"], 1)) for x in ok[:3]), inline=True)
        e.add_field(name="1M laggards vs SPY", value="\n".join("%s %s (%s)" % (x["ticker"], M.SECTORS[x["ticker"]], _pct(x["rs1m"], 1)) for x in ok[-3:][::-1]), inline=True)
        above200 = sum(1 for x in ok if x["ma200"] and x["price"] >= x["ma200"])
        up = sum(1 for x in ok if x["chg_pct"] > 0)
        e.add_field(name="Breadth", value="%d/11 sectors up today\n%d/11 above 200-day MA" % (up, above200), inline=True)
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
