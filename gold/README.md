# /gold Discord bot

Type `/gold` in your Discord server and the bot replies with an XAUUSD briefing:

- **Multi-timeframe table (1D, 4H, 15m, 5m):** trend (EMA 20/50), RSI, ATR, and the nearest resistance and support zone on each. 1D + 4H set the bias, 15m gives the zones, 5m gives the entry trigger
- **Macro:** dollar index, US 10-year yield, silver, S&P 500 futures, VIX
- **USD calendar:** high and medium-impact US events in the next 36 hours (Romania time), with a warning when high-impact data is less than 3 hours away
- **Key levels:** previous day high/low/close, 5-day high/low, today's Asian range
- **Setups:** up to two plans at the nearest 15m (or 4H) zones: entry, stop-loss, take-profit (2R or more), whether they agree with the 1D+4H bias and the 5m trend, a 5m-candle entry trigger, and the risk per 0.001 lot
- **Personal sizing (optional):** `/gold max_loss:25` adds the lot size (in 0.001-lot steps) that fits a $25 loss at the stop for each setup, or says to skip it if even 0.001 lot is too much. Without it, the briefing has no personal numbers, so it suits a shared server
- **Headlines:** gold and macro news from the last 24 hours

It only reads free market data and replies. **It cannot place trades.** The setups are rules-based zones, not advice. Gold CFDs are leveraged, so practise on a demo first. Sizing assumes 100 oz per 1.00 lot (0.01 lot = 1 oz, 0.001 lot = 0.1 oz) in 0.001-lot steps; check your broker's contract size and minimum volume.

Several people can use it at once: briefings asked for within 60 seconds of each other reuse the same data.

## 1. Create the bot (once)

1. Go to https://discord.com/developers/applications → **New Application** → name it, for example "Gold Briefing".
2. **Bot** tab → **Reset Token** → copy the token. Keep it secret: anyone with it can run your bot. Don't paste it in chats or screenshots.
3. **OAuth2 → URL Generator**: tick **bot** and **applications.commands**; under Bot Permissions tick **Send Messages** and **View Channels**. Open the generated link and add the bot to your server.
4. Optional, so `/gold` appears instantly: in Discord, **Settings → Advanced → Developer Mode** on, then right-click your server → **Copy Server ID**.

## 2. Run it

You need Python 3.9 or newer and the code from this repository (`gold/` folder).

**Windows (PowerShell):**
```powershell
cd path\to\WebSitE
py -m pip install -r gold\requirements.txt
$env:DISCORD_BOT_TOKEN = "paste-your-token-here"
$env:DISCORD_GUILD_ID = "your-server-id"   # optional
py gold\bot.py
```

**Mac / Linux:**
```bash
cd path/to/WebSitE
python3 -m pip install -r gold/requirements.txt
export DISCORD_BOT_TOKEN="paste-your-token-here"
export DISCORD_GUILD_ID="your-server-id"   # optional
python3 gold/bot.py
```

When it prints `Logged in as ...`, type `/gold` in your server. Leave the window open: the bot only answers while it runs.

**Android tablet (Termux):**

1. Install **Termux from F-Droid** (f-droid.org). The Play Store version is outdated and breaks package installs.
2. In Termux, install the tools (the build tools are needed to compile discord.py's dependencies; this takes a few minutes):
   ```bash
   pkg update -y && pkg upgrade -y
   pkg install -y python git clang make libffi openssl rust binutils
   pip install --upgrade pip wheel
   ```
3. Get the code and install the packages:
   ```bash
   git clone -b ccr-9b0d1d8d-ha75t3 https://github.com/geheeh58/website.git ~/website
   cd ~/website
   pip install -r gold/requirements.txt
   ```
4. Save the token in a private file on the tablet (once). Type `nano ~/.gold_env`, enter these two lines with your own values, then press Ctrl+O, Enter, Ctrl+X:
   ```bash
   export DISCORD_BOT_TOKEN="paste-your-token-here"
   export DISCORD_GUILD_ID="your-server-id"
   ```
   Then lock it so other apps can't read it: `chmod 600 ~/.gold_env`
5. Start the bot: `bash ~/website/gold/start-termux.sh`. It pulls the latest code, keeps the tablet awake, and restarts the bot if it crashes.
6. Keep it alive: in Android **Settings → Apps → Termux → Battery**, choose **Unrestricted** (or turn off battery optimisation), keep the tablet charging, and don't swipe Termux away from recent apps.

To stop it: press Ctrl+C twice in Termux, then run `termux-wake-unlock`.

**Always on:** run the same commands on a small cloud server (Oracle Cloud free tier, Railway, Fly.io) or a Raspberry Pi, so it works when your PC is off.

## 3. Updates

The bot runs straight from this folder. When the analysis is improved, get the new code (`git pull`, or download the folder again) and restart the bot. On Termux, `start-termux.sh` runs `git pull` each time it starts, so restarting it is enough.

## Test without Discord

```bash
python3 gold/analysis.py                  # print the briefing in the terminal
python3 gold/analysis.py --webhook URL    # also post it to a Discord webhook
```

## Data sources (free, unofficial, can lag)

| What | Source |
| --- | --- |
| Spot price | api.gold-api.com |
| Bars (1h, daily) | Yahoo Finance gold futures GC=F, shifted to spot by the live futures-spot gap |
| Macro | Yahoo Finance DX-Y.NYB, ^TNX, SI=F, ES=F, ^VIX |
| Headlines | Yahoo Finance RSS for GC=F, filtered to gold and macro topics |
| USD calendar | Forex Factory weekly feed (nfs.faireconomy.media) |

Your broker's GOLD price can differ from these by a few dollars. Check levels against xStation before acting.

## How the zones are found

- **Timeframes:** 1D (daily bars), 4H (built from 1-hour bars, aligned to 00/04/08/12/16/20 UTC), 15m and 5m, all from GC=F futures shifted to spot.
- **Trend per timeframe:** bullish if price > EMA20 > EMA50, bearish if price < EMA20 < EMA50, otherwise mixed. **Bias** is the 1D trend when the 4H agrees, otherwise "mixed".
- **Order block:** the last opposite-colour candle before a move of at least 1.5× ATR over 3 bars that breaks the prior 10-bar high (bullish) or low (bearish). Dropped once a candle closes through it.
- **Fair value gap:** a 3-candle gap not yet filled. Shown when no order block is nearby.
- **Setup:** entry at the edge of the nearest 15m zone (or 4H if no 15m zone is within reach), stop 0.25× ATR beyond it, target at the nearest liquidity (previous day or 5-day high/low, 4H/15m swings, opposite 4H zone) giving at least 2R. Graded by agreement with the 1D+4H bias and the 5m trend.
- **Trigger:** wait for price to tag the zone, then a 5m candle to close back on the trade's side of the entry.

---

# /market: day-trading brief for ETFs and the S&P 500

`/market query:<ticker>` covers one ETF or index (SPY, VOO, QQQ, IWM, ^GSPC, any sector ETF...). `/market query:overview` covers SPY, QQQ, DIA, IWM, VTI and the 11 sector ETFs (XLK, XLF, XLE, XLV, XLY, XLP, XLI, XLU, XLB, XLRE, XLC). Built for intraday trading: everything centres on today's session.

Options: **depth** `extended` (default: data + macro + headlines + analysis) or `quick` (data only); **max_loss** (optional, USD) sizes the opening-range plans in shares.

**Single ticker** (embed green/red by today's move):
- Session clock: open / opening range forming / power hour / past flat-by / pre-market / closed, minutes to the close (early closes detected), shown in each viewer's local time.
- **Today:** open, high, low, VWAP and price vs VWAP, the gap, how much of the daily ATR is already used.
- **Opening range (9:30–9:45 ET):** high/low/midpoint and when a 5-minute close broke out up or down.
- **Volume & volatility:** relative volume vs the same time on recent days, 5-minute ATR, daily ATR.
- **Key levels** around price: pre-market high/low, previous-day high/low/close, opening range, VWAP, high/low of day.
- **Opening-range breakout plans** (long above / short below the range): entry, stop at the range midpoint, 2R target, risk per share, status (waiting / triggered / failed), shares for your max_loss.
- Daily context (50/200-day averages, RSI, 1-month return) and the top holdings' moves today.

**Overview:** a table of every ETF with today's change, vs VWAP, vs SPY, opening-range breakout direction and RVOL; strongest/weakest sectors vs SPY today; breadth (sectors above VWAP, breakouts up/down); SPY's key levels and breakout plans.

**🏆 Top 3 for today** (always the final message, for any `/market` query): the best three long day-trade setups across the 16 ETFs, ranked by fixed rules. To qualify an ETF must be above VWAP with an opening-range breakout up that hasn't failed (or be within reach of the range high), not already at its 2R target, and not have broken down first. Ranked by strength vs SPY today, distance above VWAP, relative volume and freshness (extended moves are marked "wait for a pullback"). Each pick has an entry (buy now / buy stop), stop at the range midpoint, 2R target, risk per share and, with `max_loss`, the share count and position cost. If fewer than three qualify it says so; if none do, it says "no clear edge: skipping is a valid trade". When the market is closed it shows the last session's ranking for review.

**Analysis embed** (extended), headings: bias, levels to watch, volume & volatility, (sector rotation), if / then scenarios, timing & catalysts (today's USD events with a "no entries 30 min either side" warning, VIX, yields, headlines).
- **Free by default: "Automated read"**, written by fixed rules from the data. Headlines are context, never claimed as causes.
- **Optional paid upgrade: Claude's brief** with web search if `ANTHROPIC_API_KEY` is set (and `pip install -r gold/requirements-ai.txt`); falls back to the automated read if it fails.
- Neither gives buy/sell recommendations. Every response says: *For informational purposes only. Not financial advice.*

Reliability: results cached per ticker for 5 minutes; extended mode has a 30-second per-user cooldown; if news or analysis fails, the data embed is still posted with a note.

**Data (free, no keys):** Yahoo Finance 5-minute bars with pre-market (5 days, for relative volume), daily bars, fund data and holdings; Yahoo Finance RSS headlines; Forex Factory's weekly calendar. Free intraday data can lag by a minute or so: confirm prices in your broker.

## Setup for /market
1. Update the code: `cd ~/website && git pull` (no new packages needed for the free version).
2. Optional paid upgrade: `pip install -r gold/requirements-ai.txt` (compiles a few parts with Rust on Termux; a few minutes), create a key at console.anthropic.com, and add `export ANTHROPIC_API_KEY="..."` to `~/.gold_env` (see `gold/.env.example`). Skip this to stay free.
3. Restart the bot: `bash ~/website/gold/start-termux.sh`.
4. The bot needs **Embed Links** permission in the channel (in addition to View Channels and Send Messages). If embeds don't show, re-invite it with that permission ticked or add it in the channel's permissions.

## Test without Discord
```bash
python3 gold/market.py SPY               # quick data snapshot in the terminal
python3 gold/market.py overview
python3 gold/market.py QQQ --extended    # data + free automated read (or Claude's brief if ANTHROPIC_API_KEY is set)
```
