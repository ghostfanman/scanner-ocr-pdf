"""Lokale CII-Prüfung mit den offiziellen XSD- und Schematron-Dateien.

Saxon läuft in einem eigenen Prozess, damit native Bibliotheken und Tkinter
keine Thread-Lebenszyklen teilen. Es werden keine Rechnungsdaten übertragen.
"""
from pathlib import Path
import json
import sys

from lxml import etree

ROOT = Path(__file__).resolve().parent
XR_PROFILE = "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0"
FX_PROFILE = "urn:cen.eu:en16931:2017"
NS = {
    "rsm": "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100",
    "ram": "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100",
    "svrl": "http://purl.oclc.org/dsdl/svrl",
    "s": "http://www.xoev.de/de/validator/framework/1/scenarios",
}


def parse_xml(data):
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    tree = etree.fromstring(data, parser)
    if tree.getroottree().docinfo.doctype:
        raise ValueError("DOCTYPE ist in Rechnungsdateien nicht erlaubt.")
    return tree


def validate(data, kind):
    from saxonche import PySaxonProcessor

    tree = parse_xml(data)
    if tree.tag != f"{{{NS['rsm']}}}CrossIndustryInvoice":
        raise ValueError("Es wird eine CII-Rechnung erwartet.")
    profile = tree.findtext("rsm:ExchangedDocumentContext/ram:GuidelineSpecifiedDocumentContextParameter/ram:ID", namespaces=NS)
    wanted = XR_PROFILE if kind == "xrechnung" else FX_PROFILE
    if profile != wanted:
        raise ValueError(f"Falsches Rechnungsprofil: {profile!r}")
    levels = {}
    if kind == "xrechnung":
        base = ROOT / "vendor/xrechnung"
        schema = base / "resources/cii/16b/xsd/CrossIndustryInvoice_100pD16B.xsd"
        rules = [base / "resources/cii/16b/xsl/EN16931-CII-validation.xsl",
                 base / "resources/xrechnung/3.0.2/xsl/XRechnung-CII-validation.xsl"]
        scenarios = etree.parse(str(base / "scenarios.xml"))
        scenario = scenarios.xpath("//s:scenario[s:name='EN16931 XRechnung (CII)']", namespaces=NS)
        if len(scenario) != 1:
            raise ValueError("Die XRechnung-Prüfkonfiguration ist unvollständig.")
        levels = {el.text: el.get("level") for el in scenario[0].xpath("s:createReport/s:customLevel", namespaces=NS)}
    elif kind == "facturx":
        import facturx
        base = Path(facturx.__file__).parent / "xsd_and_schematron/facturx-en16931"
        schema = base / "Factur-X_EN16931.xsd"
        rules = [base / "FACTUR-X_EN16931.xslt"]
    else:
        raise ValueError("Unbekanntes Rechnungsformat.")
    etree.XMLSchema(etree.parse(str(schema))).assertValid(tree)
    errors, warnings = [], []
    with PySaxonProcessor(license=False) as proc:
        node = proc.parse_xml(xml_text=data.decode("utf-8"))
        xslt = proc.new_xslt30_processor()
        for path in rules:
            executable = xslt.compile_stylesheet(stylesheet_file=str(path))
            result = executable.transform_to_string(xdm_node=node)
            report = parse_xml(result.encode("utf-8"))
            for failure in report.findall(".//svrl:failed-assert", NS):
                code = failure.get("id", "Schematron")
                level = levels.get(code, failure.get("flag", "error")).lower()
                message = " ".join(" ".join(failure.itertext()).split())
                (warnings if level in ("warning", "information", "info") else errors).append(f"{code}: {message}")
    return {"valid": not errors, "errors": errors, "warnings": warnings,
            "standard": "XRechnung 3.0.2 (2026-08-31)" if kind == "xrechnung" else "ZUGFeRD 2.5.2 / Factur-X 1.09.2 (EN 16931)"}


if __name__ == "__main__":
    try:
        result = validate(Path(sys.argv[2]).read_bytes(), sys.argv[1])
    except Exception as exc:
        result = {"valid": False, "errors": [str(exc)], "warnings": []}
    print(json.dumps(result, ensure_ascii=False))
    sys.exit(0 if result["valid"] else 1)
