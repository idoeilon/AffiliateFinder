#!/bin/sh
# נקודת הכניסה של ה-add-on: מתזמן יומי שכותב ל-/share/affiliate-finder
# המפתחות ושעת הריצה נקראים מ-/data/options.json (ה-options של ה-add-on)
set -e

OUTPUT_DIR=/share/affiliate-finder
mkdir -p "$OUTPUT_DIR"

echo "[affiliate-finder] starting, output: $OUTPUT_DIR"
cd /app
exec python3 main.py --schedule --output "$OUTPUT_DIR"
