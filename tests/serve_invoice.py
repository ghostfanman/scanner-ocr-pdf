"""Lokaler Browser-Testserver mit Testausgabeordner. Beenden mit Strg+C."""
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from einvoice_bridge import InvoiceBridge

root = Path(__file__).resolve().parents[1]
bridge = InvoiceBridge()
bridge.set_context([], str(root / "artifacts/exports"), "deu+eng")
(root / "artifacts").mkdir(exist_ok=True)
(root / "artifacts/test-url.txt").write_text(bridge.url.rstrip("/"))
print(bridge.url, flush=True)
try:
    while True:
        time.sleep(1)
except KeyboardInterrupt:
    pass
finally:
    bridge.close()
