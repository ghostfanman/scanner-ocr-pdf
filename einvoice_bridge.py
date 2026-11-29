"""Invoice Kit lokal aus dem Scanner öffnen und geprüfte Exporte speichern."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit
import base64
import hashlib
import json
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "invoice_kit"
MAX_BODY = 40 * 1024 * 1024


def check_xml(xml, kind):
    with tempfile.TemporaryDirectory(prefix="scanner-xml-") as tmp:
        source = Path(tmp) / "invoice.xml"
        source.write_bytes(xml)
        process = subprocess.run([sys.executable, str(ROOT / "einvoice_validate.py"), kind, str(source)],
                                 capture_output=True, text=True, timeout=120)
        try:
            report = json.loads(process.stdout)
        except (ValueError, TypeError):
            raise ValueError("XML-Prüfung konnte nicht ausgeführt werden: " + process.stderr[-1500:])
        if process.returncode != 0 or not report.get("valid"):
            raise ValueError("XML-Prüfung fehlgeschlagen:\n" + "\n".join(report.get("errors", [])[:20]))
        return report


def check_pdf(pdf, xml):
    """Einbettung prüfen und die PDF/A-3b-Prüfung mit veraPDF ausführen."""
    import pikepdf
    with pikepdf.Pdf.open(BytesIO(pdf)) as doc:
        if "factur-x.xml" not in doc.attachments:
            raise ValueError("Im PDF fehlt factur-x.xml.")
        attachment = doc.attachments["factur-x.xml"]
        if attachment.get_file().read_bytes() != xml:
            raise ValueError("Die eingebettete XML stimmt nicht mit den geprüften Rechnungsdaten überein.")
        if str(attachment.obj.get("/AFRelationship")) != "/Alternative":
            raise ValueError("Der PDF-Anhang benötigt AFRelationship Alternative.")
        with doc.open_metadata() as meta:
            if str(meta.get("pdfaid:part")) != "3" or str(meta.get("pdfaid:conformance")) != "B":
                raise ValueError("Das PDF ist nicht als PDF/A-3b gekennzeichnet.")
    java = shutil.which("java")
    if not java and (ROOT / ".tools/jre/bin/java").is_file():
        java = str(ROOT / ".tools/jre/bin/java")
    jar = ROOT / ".tools/Mustang-CLI-2.26.0.jar"
    if not java or not jar.is_file():
        raise ValueError("Für die PDF/A-Prüfung fehlen Java oder Mustang. Bitte setup_einvoice.py ausführen und Java 17 oder neuer installieren.")
    from einvoice_validate import parse_xml
    with tempfile.TemporaryDirectory(prefix="scanner-pdfa-") as tmp:
        source = Path(tmp) / "invoice.pdf"
        source.write_bytes(pdf)
        proc = subprocess.run([java, "-Xmx512m", "-jar", str(jar), "--action", "validate",
                               "--source", str(source), "--disable-file-logging"],
                              cwd=tmp, capture_output=True, timeout=180)
        # Mustang may print a startup banner before its XML report.
        output = proc.stdout
        start = output.find(b"<validation")
        if start < 0:
            raise ValueError("PDF-Prüfung lieferte keinen Bericht: " + proc.stderr.decode(errors="replace")[-1000:])
        end = output.rfind(b"</validation>")
        report = parse_xml(output[start:end + len(b"</validation>")])
        # Mustang 2.26 kann trotz ungültigem PDF/A eine gültige Gesamtsummary
        # melden. Deshalb müssen die Teilprüfungen ebenfalls gültig sein.
        summaries = [report.find(path) for path in ("summary", "pdf/summary", "xml/summary")]
        if proc.returncode or any(summary is None or summary.get("status") != "valid" for summary in summaries):
            messages = [" ".join(el.itertext()).strip() for el in report.findall(".//error")]
            pdf_report = report.find("pdf")
            if pdf_report is not None:
                messages.extend(dict.fromkeys(re.findall(r"errorMessage=([^\]]+)", pdf_report.text or "")))
            raise ValueError("PDF/A-/Factur-X-Prüfung fehlgeschlagen:\n" + "\n".join(messages[:15] or [output.decode(errors="replace")[-2000:]]))
    return "Mustang 2.26.0 einschließlich veraPDF: gültig"


def save_export(folder, name, data):
    """Atomar veröffentlichen, vorhandene Dateien niemals überschreiben."""
    folder = Path(folder).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w.-]+", "_", Path(name).stem).strip(".")[:100] or "Rechnung"
    suffix = Path(name).suffix
    fd, temp_name = tempfile.mkstemp(prefix=".e-rechnung-", dir=folder)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        for i in range(10000):
            path = folder / f"{stem}{f'_{i}' if i else ''}{suffix}"
            try:
                os.link(temp, path)
                return path
            except FileExistsError:
                continue
        raise ValueError("Zu viele Dateien mit gleichem Namen im Zielordner.")
    finally:
        temp.unlink(missing_ok=True)


class InvoiceBridge:
    def __init__(self):
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.export_lock = threading.Lock()
        self.context = {"pages": [], "save_dir": str(Path.home()), "lang": "deu+eng"}
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, data, content_type="application/json; charset=utf-8", status=200):
                if not isinstance(data, bytes):
                    data = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'")
                self.end_headers()
                self.wfile.write(data)

            def route(self):
                if self.headers.get("Host") != bridge.host:
                    raise ValueError("Ungültiger Host.")
                path = unquote(urlsplit(self.path).path)
                prefix = f"/{bridge.token}/"
                if not path.startswith(prefix):
                    raise ValueError("Ungültige Sitzung. E-Rechnung erneut im Scanner öffnen.")
                return path[len(prefix):]

            def do_GET(self):
                try:
                    route = self.route()
                    with bridge.lock:
                        context = dict(bridge.context)
                    if route == "api/context":
                        return self.reply({"pages": len(context["pages"]), "save_dir": context["save_dir"]})
                    if route.startswith("api/page/"):
                        from PIL import Image, ImageOps
                        index = int(route.rsplit("/", 1)[1])
                        if index < 0 or index >= len(context["pages"]):
                            raise ValueError("Diese Scanseite gibt es nicht.")
                        with Image.open(context["pages"][index]) as im:
                            im = ImageOps.exif_transpose(im).convert("RGB")
                            im.thumbnail((1600, 2200))
                            buf = BytesIO(); im.save(buf, "JPEG", quality=85)
                        return self.reply(buf.getvalue(), "image/jpeg")
                    path = (WEB / (route or "index.html")).resolve()
                    if not path.is_relative_to(WEB) or not path.is_file() or path.suffix not in (".html", ".js", ".css", ".svg"):
                        return self.reply({"error": "Nicht gefunden"}, status=404)
                    self.reply(path.read_bytes(), mimetypes.guess_type(path)[0] or "application/octet-stream")
                except Exception as exc:
                    self.reply({"error": str(exc)}, status=400)

            def do_POST(self):
                try:
                    route = self.route()
                    if self.headers.get("Origin") != bridge.origin or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                        raise ValueError("Diese Anfrage stammt nicht aus dem lokalen Rechnungsfenster.")
                    size = int(self.headers.get("Content-Length", 0))
                    if size <= 0 or size > MAX_BODY:
                        raise ValueError("Ungültige Dateigröße (maximal 40 MB).")
                    data = json.loads(self.rfile.read(size))
                    with bridge.lock:
                        context = dict(bridge.context)
                    if route == "api/ocr":
                        import pytesseract
                        from PIL import Image
                        texts = []
                        for i, path in enumerate(context["pages"]):
                            with Image.open(path) as im:
                                texts.append(f"Seite {i + 1}\n" + pytesseract.image_to_string(im, lang=context["lang"], timeout=120))
                        return self.reply({"text": "\n\n".join(texts) or "Keine Scanseiten vorhanden."})
                    if route != "api/export":
                        raise ValueError("Unbekannte Aktion.")
                    if not data.get("reviewed"):
                        raise ValueError("Bitte die Rechnungsdaten vor dem Export prüfen und bestätigen.")
                    with bridge.export_lock:
                        kind = data.get("kind")
                        if kind not in ("xrechnung", "facturx"):
                            raise ValueError("Unbekanntes Format.")
                        xml = data["xml"].encode("utf-8")
                        report = check_xml(xml, kind)
                        output = xml
                        if kind == "facturx":
                            output = base64.b64decode(data["pdf"], validate=True)
                            report["pdf_validation"] = check_pdf(output, xml)
                        extension = ".xml" if kind == "xrechnung" else ".pdf"
                        filename = str(data.get("name", "Rechnung"))
                        if Path(filename).suffix.lower() != extension:
                            raise ValueError("Dateiendung und Exportformat stimmen nicht überein.")
                        path = save_export(context["save_dir"], filename, output)
                        report.update({"file": path.name, "sha256": hashlib.sha256(output).hexdigest()})
                        report_error = None
                        try:
                            save_export(path.parent, path.name + ".pruefung.json", json.dumps(report, indent=2, ensure_ascii=False).encode())
                        except OSError as exc:
                            report_error = f"Prüfbericht konnte nicht gespeichert werden: {exc}"
                        self.reply({"path": str(path), "report": report, "report_error": report_error})
                except Exception as exc:
                    self.reply({"error": str(exc)}, status=400)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.host = f"127.0.0.1:{self.server.server_port}"
        self.origin = f"http://{self.host}"
        self.url = f"{self.origin}/{self.token}/"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def set_context(self, pages, save_dir, lang):
        with self.lock:
            self.context = {"pages": list(pages), "save_dir": str(Path(save_dir).expanduser().resolve()), "lang": lang}

    def open(self):
        if not webbrowser.open(self.url):
            raise RuntimeError(f"Browser konnte nicht geöffnet werden. Adresse: {self.url}")

    def close(self):
        self.server.shutdown()
        self.server.server_close()
