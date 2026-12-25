#!/usr/bin/env bash
# Builds ../DataRescue-capstone.zip from this folder: code, docs, report, deck, the merged evaluation results and the
# smoke-run evidence. Leaves out secrets (.env), virtualenvs, caches, and result folders that were superseded or spoiled.
# Refuses to build if PROCESS_LOG.md still carries the draft banner or if anything that looks like a key is inside.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="../DataRescue-capstone.zip"

if grep -q "Delete this line" PROCESS_LOG.md; then
  echo "PROCESS_LOG.md still has the draft banner: rewrite it in your own words and delete that line first."; exit 1
fi

if grep -q -E "REQUIRED BY THE ASSIGNMENT|^\[[A-Z]" PROCESS_LOG.md; then
  echo "PROCESS_LOG.md still has template comments or [bracketed prompts]: replace them with your own text first."; exit 1
fi
WORDS=$(sed -e 's/<!--.*-->//' -e '/^#/d' PROCESS_LOG.md | sed -e 's/[*`]//g' | wc -w | tr -d ' ')
if [ "$WORDS" -lt 200 ] || [ "$WORDS" -gt 330 ]; then
  echo "PROCESS_LOG.md body has $WORDS words; the assignment asks for 200-300 (headings not counted)."; exit 1
fi
echo "PROCESS_LOG.md: $WORDS words (headings not counted)"

KEEP_RESULTS="run_20261210_115031_merged run_20261209_014713 run_20261209_020909 run_20261209_024229 run_20261209_030903"
EXCLUDES=(-x ".env" -x ".env.*" -x "*/.env" -x ".venv/*" -x "*/node_modules/*" -x "node_modules/*" -x "*/__pycache__/*"
          -x "*.pyc" -x ".pytest_cache/*" -x "*/.DS_Store" -x ".DS_Store" -x ".git/*" -x "evals/results/*")
[ -f .env.example ] || { echo "missing .env.example"; exit 1; }

rm -f "$OUT.tmp.zip"
zip -qr "$OUT.tmp.zip" . "${EXCLUDES[@]}" -i "*" || true
zip -q "$OUT.tmp.zip" .env.example
for d in $KEEP_RESULTS; do
  [ -d "evals/results/$d" ] && zip -qr "$OUT.tmp.zip" "evals/results/$d" -x "*/.DS_Store"
done

if unzip -l "$OUT.tmp.zip" | awk '{print $4}' | grep -E '(^|/)\.env$'; then echo "a .env file got in: refusing"; rm -f "$OUT.tmp.zip"; exit 1; fi
TMP=$(mktemp -d); unzip -q "$OUT.tmp.zip" -d "$TMP"
if grep -rIl -E "nvapi-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|-----BEGIN (RSA |EC )?PRIVATE KEY" "$TMP" ; then
  echo "something that looks like a key is inside (files above): refusing"; rm -rf "$TMP" "$OUT.tmp.zip"; exit 1
fi
rm -rf "$TMP"
mv "$OUT.tmp.zip" "$OUT"
echo "built $OUT: $(unzip -l "$OUT" | tail -1 | awk '{print $2}') files, $(du -h "$OUT" | cut -f1)"
