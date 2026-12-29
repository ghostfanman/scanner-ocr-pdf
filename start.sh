#!/bin/bash
# Startet Scanner·OCR·PDF in der venv
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$SCRIPT_DIR/venv/bin/python" "$SCRIPT_DIR/scanner_ocr_improved.py" "$@"
