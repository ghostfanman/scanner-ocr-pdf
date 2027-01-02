#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
#  install.sh :  Scanner·OCR·PDF  Installationsskript
#  Erstellt eine virtuelle Python-Umgebung und installiert alle Abhängigkeiten
# ─────────────────────────────────────────────────────────────────────────────
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SCRIPT_DIR/venv"
DESKTOP_FILE="$HOME/.local/share/applications/scanner-ocr.desktop"

echo ""
echo "═══════════════════════════════════════════════════════"
echo "  HP Scanner  ·  OCR  ·  PDF :  Installation"
echo "═══════════════════════════════════════════════════════"
echo ""

# ── 1. System-Pakete ──────────────────────────────────────────────────────────
echo "[ 1/4 ]  Installiere System-Pakete …"
sudo apt-get update -qq
sudo apt-get install -y \
    sane-utils \
    tesseract-ocr \
    tesseract-ocr-deu \
    tesseract-ocr-eng \
    ghostscript \
    poppler-utils \
    default-jre-headless \
    python3 \
    python3-venv \
    python3-tk \
    python3-dev \
    libsane1

echo "         ✓ System-Pakete installiert"
echo ""

# ── 2. Virtuelle Umgebung ─────────────────────────────────────────────────────
echo "[ 2/4 ]  Erstelle virtuelle Python-Umgebung …"
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "         Python 3.11 oder neuer ist nötig, weil ältere Versionen keine"
    echo "         abgesicherte Bildbibliothek (Pillow 13) mehr bekommen."
    exit 1
fi
if [ -d "$VENV_DIR" ]; then
    echo "         Bestehende venv wird weiterverwendet."
else
    python3 -m venv "$VENV_DIR" --system-site-packages
fi
source "$VENV_DIR/bin/activate"

echo "         ✓ venv erstellt: $VENV_DIR"
echo ""

# ── 3. Python-Pakete ──────────────────────────────────────────────────────────
echo "[ 3/4 ]  Installiere Python-Pakete in venv …"
pip install --upgrade pip --quiet
pip install -r "$SCRIPT_DIR/requirements.txt" --quiet
python3 "$SCRIPT_DIR/setup_einvoice.py"

echo "         ✓ Python-Pakete installiert"
echo ""

# ── 4. Starter + Desktop-Eintrag ──────────────────────────────────────────────
echo "[ 4/4 ]  Erstelle Starter-Script und Desktop-Eintrag …"

# start.sh
cat > "$SCRIPT_DIR/start.sh" << EOF
#!/bin/bash
# Startet Scanner·OCR·PDF in der venv
set -euo pipefail
SCRIPT_DIR="\$(cd "\$(dirname "\${BASH_SOURCE[0]}")" && pwd)"
exec "\$SCRIPT_DIR/venv/bin/python" "\$SCRIPT_DIR/scanner_ocr_improved.py"
EOF
chmod +x "$SCRIPT_DIR/start.sh"

# .desktop-Eintrag (Anwendungsmenü / Doppelklick)
mkdir -p "$HOME/.local/share/applications"
cat > "$DESKTOP_FILE" << EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=HP Scanner OCR PDF
Comment=Scannen · OCR · als PDF speichern
Exec=bash $SCRIPT_DIR/start.sh %F
MimeType=application/pdf;image/png;image/jpeg;image/tiff;image/bmp;image/webp;
Icon=scanner
Terminal=false
Categories=Office;Utility;
Keywords=Scanner;OCR;PDF;HP;
EOF
chmod +x "$DESKTOP_FILE"

# Desktop-Verknüpfung (falls Desktop vorhanden)
if [ -d "$HOME/Desktop" ]; then
    cp "$DESKTOP_FILE" "$HOME/Desktop/scanner-ocr.desktop"
    chmod +x "$HOME/Desktop/scanner-ocr.desktop"
    echo "         ✓ Desktop-Verknüpfung erstellt"
fi

echo "         ✓ start.sh erstellt"
echo "         ✓ Anwendungsmenü-Eintrag erstellt"
echo ""

# ── Zusammenfassung ───────────────────────────────────────────────────────────
deactivate
echo "═══════════════════════════════════════════════════════"
echo "  ✓  Installation abgeschlossen!"
echo ""
echo "  Starten:"
echo "    bash $SCRIPT_DIR/start.sh"
echo ""
echo "  Oder Doppelklick auf Desktop-Symbol:"
echo "    ~/Desktop/scanner-ocr.desktop"
echo "═══════════════════════════════════════════════════════"
echo ""
