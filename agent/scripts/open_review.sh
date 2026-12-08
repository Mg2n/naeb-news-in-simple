#!/bin/zsh
# What "News In Simple.app" runs (make launcher): start the review app if it is not running,
# then open the latest issue's Ready to send page in the default browser.
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
URL="http://127.0.0.1:8000"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.cargo/bin:$PATH"

up() { curl -fsS -o /dev/null --max-time 1 "$URL/"; }

if ! up; then
  mkdir -p "$REPO/data/logs"
  (cd "$REPO" && nohup make review > "$REPO/data/logs/review-app.log" 2>&1 < /dev/null &)
  for _ in {1..60}; do up && break; sleep 0.5; done
  if ! up; then
    echo "The review app did not start: see $REPO/data/logs/review-app.log" >&2
    exit 1
  fi
fi
open "$URL/latest"
