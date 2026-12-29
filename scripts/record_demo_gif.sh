#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LANG_MODE="${1:-zh}"
case "$LANG_MODE" in
  zh)
    DEMO_LANG="zh_CN.UTF-8"
    OUT_GIF="$REPO_ROOT/assets/demo.gif"
    ;;
  en)
    DEMO_LANG="en_US.UTF-8"
    OUT_GIF="$REPO_ROOT/assets/demo-en.gif"
    ;;
  *)
    echo "Usage: $0 [zh|en]" >&2
    exit 2
    ;;
esac

CAST_FILE="${TMPDIR:-/tmp}/cotouch-demo-${LANG_MODE}.cast"

for cmd in asciinema agg; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Missing required tool: $cmd" >&2
    echo 'Install asciinema (pip install --user asciinema) and agg (https://github.com/asciinema/agg/releases).' >&2
    exit 1
  fi
done

if [[ -n "${COTOUCH_BIN:-}" ]]; then
  DEMO_BIN="$COTOUCH_BIN"
elif [[ -x "$REPO_ROOT/target/release/cotouch" ]]; then
  DEMO_BIN="$REPO_ROOT/target/release/cotouch"
elif command -v cotouch >/dev/null 2>&1; then
  DEMO_BIN="$(command -v cotouch)"
else
  echo "Missing native cotouch binary. Build with 'cargo build --release -p cotouch-cli', install cotouch, or set COTOUCH_BIN." >&2
  exit 1
fi

if [[ ! -x "$DEMO_BIN" ]]; then
  echo "cotouch binary is not executable: $DEMO_BIN" >&2
  exit 1
fi
DEMO_BIN_Q="$(printf '%q' "$DEMO_BIN")"

mkdir -p "$(dirname "$OUT_GIF")"

RUNNER="$(mktemp "${TMPDIR:-/tmp}/cotouch-demo-run.XXXXXX.sh")"
trap 'rm -f "$RUNNER" "$CAST_FILE"' EXIT

cat >"$RUNNER" <<EOF
#!/usr/bin/env bash
set -euo pipefail
cd "$REPO_ROOT"
printf '\033[1;32m\$\033[0m '
cmd='cotouch demo'
sleep 0.4
for ((i=0; i<\${#cmd}; i++)); do
  printf '%s' "\${cmd:i:1}"
  sleep 0.06
done
sleep 0.35
printf '\n'
env -u LC_ALL -u LC_MESSAGES -u LANGUAGE LANG="$DEMO_LANG" $DEMO_BIN_Q demo
sleep 0.3
EOF
chmod +x "$RUNNER"

asciinema rec --overwrite --cols 100 --rows 15 -c "$RUNNER" "$CAST_FILE"

agg \
  --text-font-family "DejaVu Sans Mono,Noto Sans Mono CJK SC,Noto Sans CJK SC" \
  --emoji-font-family "Noto Color Emoji" \
  --font-size 16 \
  --line-height 1.45 \
  --theme github-dark \
  --cols 100 \
  --rows 15 \
  --last-frame-duration 5 \
  "$CAST_FILE" \
  "$OUT_GIF"

ls -lh "$OUT_GIF"
