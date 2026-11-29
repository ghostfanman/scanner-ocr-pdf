"""Prüft alle vom Browser erzeugten Testrechnungen einschließlich PDF/A."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys

import pikepdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from einvoice_bridge import check_pdf, check_xml

root = Path(__file__).resolve().parents[1]


def check(pdf):
    with pikepdf.Pdf.open(pdf) as doc:
        xml = doc.attachments["factur-x.xml"].get_file().read_bytes()
    return {"name": pdf.stem,
            "xrechnung": check_xml(pdf.with_suffix(".xml").read_bytes(), "xrechnung"),
            "facturx": check_xml(xml, "facturx"),
            "pdf": check_pdf(pdf.read_bytes(), xml)}


if __name__ == "__main__":
    files = list((root / "artifacts/samples").glob("*.pdf"))
    if not files:
        sys.exit("Zuerst die Browser-Testdateien erzeugen, siehe README.md.")
    results = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {pool.submit(check, file): file for file in files}
        for future in as_completed(jobs):
            try:
                result = future.result()
                print(result["name"], "OK", flush=True)
            except Exception as exc:
                result = {"name": jobs[future].stem, "error": str(exc)}
                print(result["name"], "FEHLER:", exc, flush=True)
            results.append(result)
    (root / "artifacts/validation.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
    sys.exit(1 if any("error" in r for r in results) else 0)
