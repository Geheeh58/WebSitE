"""Discord bot: /gold posts the XAUUSD briefing from gold/analysis.py;
/market posts an ETF / S&P 500 research brief from gold/market.py.

Setup: see gold/README.md. Needs `pip install -r gold/requirements.txt` and the
bot token in the DISCORD_BOT_TOKEN environment variable (never in code or chat).
Optional DISCORD_GUILD_ID makes the commands appear in your server instantly; without
it Discord can take up to an hour to show a new command. Optional ANTHROPIC_API_KEY
enables the AI-written analysis in /market (extended depth); CLAUDE_MODEL overrides
the model (default claude-sonnet-5-5).

The bot only reads market data and replies. It cannot place trades.
"""
import asyncio
import datetime
import os
import sys
import time

import discord
from discord import app_commands

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analysis  # noqa: E402
import market  # noqa: E402
import market_discord as md  # noqa: E402

TOKEN = os.environ.get("DISCORD_BOT_TOKEN")
GUILD_ID = os.environ.get("DISCORD_GUILD_ID")

intents = discord.Intents.default()
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
_lock = asyncio.Lock()
_market_lock = asyncio.Lock()
_cooldown = {}  # user id -> time of their last extended /market
COOLDOWN_SECONDS = 30
MARKET_SUGGESTIONS = ["overview", "SPY", "VOO", "IVV", "QQQ", "DIA", "IWM", "VTI", "^GSPC",
                      "XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLU", "XLB", "XLRE", "XLC", "SMH", "GLD", "TLT"]


def log(msg):
    print("%s  %s" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


@tree.command(name="gold", description="XAUUSD briefing: price, trend, macro, USD events, levels, order blocks, setups, news")
@app_commands.describe(max_loss="Optional: your max loss per trade in USD, to size each setup in lots (e.g. 25)")
async def gold(interaction: discord.Interaction, max_loss: app_commands.Range[float, 1, 100000] = None):
    t0 = time.monotonic()
    who = "%s in #%s" % (interaction.user, getattr(interaction.channel, "name", "DM"))
    try:
        await interaction.response.defer(thinking=True)
    except Exception as e:
        log("/gold from %s: could not acknowledge in time (%s). The tablet's connection may have been asleep." % (who, e))
        return
    log("/gold from %s (max_loss=%s): acknowledged in %.1fs" % (who, max_loss, time.monotonic() - t0))
    try:
        async with _lock:  # one fetch at a time; briefings within 60 s reuse the same data
            text = await asyncio.wait_for(asyncio.to_thread(analysis.briefing, max_loss), timeout=90)
    except Exception as e:  # say what failed instead of going silent
        log("/gold from %s: briefing failed: %s: %s" % (who, type(e).__name__, e))
        await interaction.followup.send("Gold briefing failed: %s: %s" % (type(e).__name__, e))
        return
    parts = analysis.chunks(text)
    try:
        await interaction.followup.send(parts[0])
        for p in parts[1:]:
            await interaction.followup.send(p)
    except Exception as e:
        log("/gold from %s: could not post the reply (%s). Check the bot can View Channel and Send Messages there." % (who, e))
        return
    log("/gold from %s: answered in %.1fs" % (who, time.monotonic() - t0))


def _ai_error_text(e):
    """Short, user-facing reason for an AI-step failure."""
    try:
        import anthropic
    except ImportError:
        return "the anthropic package isn't installed (pip install -r gold/requirements-ai.txt)"
    if isinstance(e, anthropic.AuthenticationError):
        return "the Anthropic API key was rejected"
    if isinstance(e, anthropic.RateLimitError):
        return "Anthropic rate limit reached, try again in a minute"
    if isinstance(e, anthropic.APIStatusError):
        return "Anthropic API error %s" % e.status_code
    if isinstance(e, anthropic.APIConnectionError):
        return "couldn't reach the Anthropic API"
    if isinstance(e, asyncio.TimeoutError):
        return "the analysis took too long"
    return "%s: %s" % (type(e).__name__, e)


async def _market_autocomplete(interaction: discord.Interaction, current: str):
    cur = current.strip().upper()
    hits = [s for s in MARKET_SUGGESTIONS if s.upper().startswith(cur)] or ([current.strip()] if cur else MARKET_SUGGESTIONS)
    return [app_commands.Choice(name=s, value=s) for s in hits[:25]]


@tree.command(name="market", description="Day-trading brief on an ETF or index (SPY, QQQ, ^GSPC...) or 'overview' for the whole market")
@app_commands.describe(query="A ticker like SPY, VOO, QQQ, IWM, ^GSPC, or 'overview' for broad + sector ETFs",
                       depth="quick = data only; extended (default) = data + news + analysis",
                       max_loss="Optional: your max loss per trade in USD, to size the opening-range plans in shares")
@app_commands.choices(depth=[app_commands.Choice(name="extended (data + news + AI analysis)", value="extended"),
                             app_commands.Choice(name="quick (data only)", value="quick")])
@app_commands.autocomplete(query=_market_autocomplete)
async def market_cmd(interaction: discord.Interaction, query: str, depth: app_commands.Choice[str] = None,
                     max_loss: app_commands.Range[float, 1, 100000] = None):
    t0 = time.monotonic()
    mode = depth.value if depth else "extended"
    who = "%s in #%s" % (interaction.user, getattr(interaction.channel, "name", "DM"))
    if mode == "extended":  # per-user cooldown, answered before deferring so it can be private
        wait = COOLDOWN_SECONDS - (time.monotonic() - _cooldown.get(interaction.user.id, -1e9))
        if wait > 0:
            try:
                await interaction.response.send_message(
                    "⏳ Extended research is on a %ds cooldown: try again in %ds, or use `depth: quick` now." % (COOLDOWN_SECONDS, wait + 1),
                    ephemeral=True)
            except Exception as e:
                log("/market from %s: could not send cooldown notice (%s)" % (who, e))
            return
        _cooldown[interaction.user.id] = time.monotonic()
    try:
        await interaction.response.defer(thinking=True)
    except Exception as e:
        log("/market from %s: could not acknowledge in time (%s). The tablet's connection may have been asleep." % (who, e))
        return
    log("/market %s from %s (depth=%s): acknowledged in %.1fs" % (query, who, mode, time.monotonic() - t0))

    try:
        async with _market_lock:  # one fetch at a time; results are cached per ticker for 5 minutes
            r = await asyncio.wait_for(asyncio.to_thread(market.research, query, mode), timeout=90)
    except market.InvalidTicker as e:
        log("/market %s from %s: invalid ticker (%s)" % (query, who, e))
        await interaction.edit_original_response(content="❌ Unknown or invalid ticker `%s`: %s. Try SPY, QQQ, IWM, ^GSPC, or `overview`." % (query[:20], e))
        return
    except Exception as e:
        log("/market %s from %s: data failed: %s: %s" % (query, who, type(e).__name__, e))
        await interaction.edit_original_response(content="Market data failed: %s: %s. Try again in a minute." % (type(e).__name__, e))
        return

    data_embed = md.overview_embed(r, max_loss) if r["mode"] == "overview" else md.ticker_embed(r, max_loss)
    color = data_embed.color
    embeds = [data_embed]
    if mode == "extended":
        brief = None
        if os.environ.get("ANTHROPIC_API_KEY"):  # optional paid upgrade: Claude-written brief with web search
            try:
                text, model = await asyncio.wait_for(asyncio.to_thread(market.ai_brief, r), timeout=180)
                brief = md.brief_embeds(r, text, model, color)
            except Exception as e:
                log("/market %s from %s: AI brief failed: %s: %s" % (query, who, type(e).__name__, e))
                r["notes"].append("AI analysis unavailable (%s); showing the automated read instead." % _ai_error_text(e))
        if brief is None:  # free default: rules-based read of the same data
            try:
                brief = md.brief_embeds(r, market.rules_brief(r), None, color)
            except Exception as e:
                log("/market %s from %s: automated read failed: %s: %s" % (query, who, type(e).__name__, e))
                r["notes"].append("Analysis unavailable (%s). Data above is complete." % type(e).__name__)
        embeds += brief or []
    try:
        top3 = md.top3_embed(r, max_loss)  # always the final message
    except Exception as e:
        log("/market %s from %s: top-3 failed: %s: %s" % (query, who, type(e).__name__, e))
        top3 = None
        r["notes"].append("Top-3 ranking unavailable (%s)." % type(e).__name__)
    md.notes_field(data_embed, r["notes"])

    try:
        msgs = md.group(embeds)
        await interaction.edit_original_response(content=None, embeds=msgs[0])
        for m in msgs[1:]:
            await interaction.followup.send(embeds=m)
        if top3:
            await interaction.followup.send(embeds=[top3])
    except Exception as e:
        log("/market %s from %s: could not post the reply (%s). Check the bot can View Channel, Send Messages and Embed Links there." % (query, who, e))
        return
    log("/market %s from %s: answered in %.1fs (%d embed(s), cached=%s)" % (query, who, time.monotonic() - t0, len(embeds), r["cached"]))


@client.event
async def on_ready():
    if GUILD_ID:
        guild = discord.Object(id=int(GUILD_ID))
        tree.copy_global_to(guild=guild)
        synced = await tree.sync(guild=guild)
    else:
        synced = await tree.sync()
    log("Logged in as %s; %d command(s) synced%s" % (client.user, len(synced), " to your server" if GUILD_ID else " globally"))


@client.event
async def on_disconnect():
    log("Disconnected from Discord (network asleep or lost). It reconnects automatically when the network is back.")


@client.event
async def on_resumed():
    log("Reconnected to Discord.")


if __name__ == "__main__":
    if not TOKEN:
        sys.exit("Set DISCORD_BOT_TOKEN first (see gold/README.md).")
    client.run(TOKEN)
