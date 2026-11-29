"""Stellt die lokalen Prüfwerkzeuge bereit. Überträgt keine Rechnungsdaten."""
from pathlib import Path
import argparse
import hashlib
import io
import shutil
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parent
MUSTANG_URL = "https://repo.maven.apache.org/maven2/org/mustangproject/Mustang-CLI/2.26.0/Mustang-CLI-2.26.0.jar"
MUSTANG_SHA = "42d7868cb68264874a7b8cab4c3587b03b23ccc7cd72373da917f66758bb9736"
JAVA_URL = "https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.20.1%2B1/OpenJDK17U-jre_x64_linux_hotspot_17.0.20.1_1.tar.gz"
JAVA_SHA = "0b2b640e3046b64c8ec504de0ab9d91bb5610182bda21fad454681ce54d45a62"


def download(url, digest):
    print("Lade", url, flush=True)
    with urllib.request.urlopen(url, timeout=180) as response:
        content = response.read()
    if hashlib.sha256(content).hexdigest() != digest:
        raise RuntimeError("Prüfsumme des Downloads stimmt nicht überein.")
    return content


def setup(with_java=False):
    target = ROOT / ".tools"
    target.mkdir(exist_ok=True)
    jar = target / "Mustang-CLI-2.26.0.jar"
    if not jar.is_file() or hashlib.sha256(jar.read_bytes()).hexdigest() != MUSTANG_SHA:
        temp = jar.with_suffix(".download")
        temp.write_bytes(download(MUSTANG_URL, MUSTANG_SHA))
        temp.replace(jar)
    if with_java and not (target / "jre/bin/java").is_file():
        import platform
        import tempfile
        if platform.system() != "Linux" or platform.machine() not in ("x86_64", "AMD64"):
            raise RuntimeError("Bitte Java 17 oder neuer über die Paketverwaltung installieren.")
        with tempfile.TemporaryDirectory(dir=target) as tmp:
            with tarfile.open(fileobj=io.BytesIO(download(JAVA_URL, JAVA_SHA))) as archive:
                archive.extractall(tmp, filter="data")
            extracted = next(Path(tmp).iterdir())
            shutil.move(str(extracted), target / "jre")
    print("Mustang 2.26.0 ist bereit.")
    if not shutil.which("java") and not (target / "jre/bin/java").exists():
        print("Für den PDF-Export fehlt noch Java 17+. Alternativ: python setup_einvoice.py --with-java")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--with-java", action="store_true", help="Temurin JRE für Linux x86_64 lokal installieren")
    setup(parser.parse_args().with_java)
