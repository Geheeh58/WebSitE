#!/data/data/com.termux/files/usr/bin/bash
# Start the /gold bot on Termux. Reads the token from ~/.gold_env (created once, see gold/README.md).
cd "$(dirname "$0")/.." || exit 1
if [ ! -f "$HOME/.gold_env" ]; then
  echo "Missing ~/.gold_env. Create it with: nano ~/.gold_env  (see gold/README.md, Termux section)"; exit 1
fi
. "$HOME/.gold_env"
termux-wake-lock 2>/dev/null   # keep running with the screen off
git pull -q 2>/dev/null && echo "Code up to date."
while true; do
  python gold/bot.py
  echo "Bot stopped (exit $?). Restarting in 15 s... (Ctrl+C to quit)"
  sleep 15
done
