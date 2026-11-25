"""Discord bot: /gold posts the XAUUSD briefing from gold/analysis.py.

Setup: see gold/README.md. Needs `pip install -r gold/requirements.txt` and the
bot token in the DISCORD_BOT_TOKEN environment variable (never in code or chat).
Optional DISCORD_GUILD_ID makes /gold appear in your server instantly; without
it Discord can take up to an hour to show a new command.

The bot only reads market data and replies. It cannot place trades.
"""
import asyncio
import os
import sys

import discord
from discord import app_commands

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analysis  # noqa: E402

TOKEN = os.environ.get("DISCORD_BOT_TOKEN")
GUILD_ID = os.environ.get("DISCORD_GUILD_ID")

intents = discord.Intents.default()
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)
_lock = asyncio.Lock()


@tree.command(name="gold", description="XAUUSD briefing: price, trend, macro, USD events, levels, order blocks, setups, news")
@app_commands.describe(max_loss="Optional: your max loss per trade in USD, to size each setup in lots (e.g. 25)")
async def gold(interaction: discord.Interaction, max_loss: app_commands.Range[float, 1, 100000] = None):
    await interaction.response.defer(thinking=True)
    try:
        async with _lock:  # one fetch at a time; briefings within 60 s reuse the same data
            text = await asyncio.wait_for(asyncio.to_thread(analysis.briefing, max_loss), timeout=90)
    except Exception as e:  # say what failed instead of going silent
        await interaction.followup.send("Gold briefing failed: %s: %s" % (type(e).__name__, e))
        return
    parts = analysis.chunks(text)
    await interaction.followup.send(parts[0])
    for p in parts[1:]:
        await interaction.followup.send(p)


@client.event
async def on_ready():
    if GUILD_ID:
        guild = discord.Object(id=int(GUILD_ID))
        tree.copy_global_to(guild=guild)
        synced = await tree.sync(guild=guild)
    else:
        synced = await tree.sync()
    print("Logged in as %s; %d command(s) synced%s" % (client.user, len(synced), " to your server" if GUILD_ID else " globally"))


if __name__ == "__main__":
    if not TOKEN:
        sys.exit("Set DISCORD_BOT_TOKEN first (see gold/README.md).")
    client.run(TOKEN)
