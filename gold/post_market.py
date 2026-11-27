"""Post the /market report (data + automated read + Top 3) to a Discord webhook.

Same embeds as the bot's /market command, for scheduled runs without the bot:
    python3 gold/post_market.py overview --webhook URL [--max-loss 5]
    python3 gold/post_market.py SPY --dry-run          # print sizes, post nothing

Needs discord.py (gold/requirements.txt) only to build the embeds; no bot token.
"""
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market  # noqa: E402
import market_discord as md  # noqa: E402

UA = {"Content-Type": "application/json", "User-Agent": "market-briefing/1.0"}


def build(query, max_loss=None):
    r = market.research(query, "extended")
    data = md.overview_embed(r, max_loss) if r["mode"] == "overview" else md.ticker_embed(r, max_loss)
    embeds = [data]
    if os.environ.get("ANTHROPIC_API_KEY"):
        try:
            text, model = market.ai_brief(r)
            embeds += md.brief_embeds(r, text, model, data.color)
        except Exception as e:
            r["notes"].append("AI analysis unavailable (%s); showing the automated read." % type(e).__name__)
            embeds += md.brief_embeds(r, market.rules_brief(r), None, data.color)
    else:
        embeds += md.brief_embeds(r, market.rules_brief(r), None, data.color)
    top3 = md.top3_embed(r, max_loss)
    md.notes_field(data, r["notes"])
    msgs = md.group(embeds)
    if top3:
        msgs.append([top3])  # always the final message
    return msgs


def post(url, msgs, username="Market Briefing"):
    for m in msgs:
        body = json.dumps({"username": username, "embeds": [e.to_dict() for e in m]}).encode()
        for attempt in range(3):
            try:
                urllib.request.urlopen(urllib.request.Request(url, data=body, headers=UA), timeout=20)
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 2:
                    time.sleep(2)
                    continue
                raise RuntimeError("Discord webhook HTTP %s: %s" % (e.code, e.read()[:200]))
        time.sleep(0.6)


if __name__ == "__main__":
    args = sys.argv[1:]
    query = args[0] if args and not args[0].startswith("--") else "overview"
    ml = float(args[args.index("--max-loss") + 1]) if "--max-loss" in args else None
    msgs = build(query, ml)
    print("%d message(s): %s" % (len(msgs), [[e.title for e in m] for m in msgs]))
    if "--webhook" in args and "--dry-run" not in args:
        post(args[args.index("--webhook") + 1], msgs)
        print("posted")
