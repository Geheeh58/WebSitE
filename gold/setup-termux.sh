#!/data/data/com.termux/files/usr/bin/bash
# One-time setup of the /gold Discord bot on Termux (Android).
# Run:  curl -fsSL https://raw.githubusercontent.com/geheeh58/website/ccr-9b0d1d8d-ha75t3/gold/setup-termux.sh -o setup.sh && bash setup.sh
set -e
REPO=https://github.com/geheeh58/website.git
BRANCH=ccr-9b0d1d8d-ha75t3
DIR="$HOME/website"

echo "== 1/4 Installing tools (this can take 5-15 minutes) =="
pkg update -y
yes "" | pkg upgrade -y || true
pkg install -y python git clang make libffi openssl rust binutils
pip install --upgrade pip wheel

echo "== 2/4 Downloading the bot =="
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" pull -q
else
  git clone -q -b "$BRANCH" "$REPO" "$DIR"
fi

echo "== 3/4 Installing Python packages =="
pip install -r "$DIR/gold/requirements.txt"

echo "== 4/4 Your Discord bot details =="
if [ -f "$HOME/.gold_env" ]; then
  read -r -p "~/.gold_env already exists. Replace it? [y/N] " ans
else
  ans=y
fi
if [ "$ans" = "y" ] || [ "$ans" = "Y" ]; then
  read -r -s -p "Paste the bot token (hidden while you paste), then Enter: " TOKEN; echo
  read -r -p "Paste your server ID, then Enter: " GUILD; echo
  read -r -s -p "Optional, paid: Anthropic API key for Claude-written /market briefs (hidden; just press Enter to skip and stay free): " AKEY; echo
  if [ -z "$TOKEN" ]; then echo "No token given. Run this script again."; exit 1; fi
  umask 077
  printf 'export DISCORD_BOT_TOKEN="%s"\nexport DISCORD_GUILD_ID="%s"\n' "$TOKEN" "$GUILD" > "$HOME/.gold_env"
  if [ -n "$AKEY" ]; then printf 'export ANTHROPIC_API_KEY="%s"\n' "$AKEY" >> "$HOME/.gold_env"; fi
  unset AKEY
  chmod 600 "$HOME/.gold_env"
  unset TOKEN
  echo "Saved to ~/.gold_env (only Termux can read it)."
fi

echo
echo "Setup done. Starting the bot now. Next time, start it with:"
echo "  bash ~/website/gold/start-termux.sh"
echo
exec bash "$DIR/gold/start-termux.sh"
