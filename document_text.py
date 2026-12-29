"""Angaben aus dem erkannten Text von Belegen lesen. Ohne Oberfläche und Dateizugriff."""
from datetime import date
from typing import Any
import itertools
import re

MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember")
FACT_KEYS = ("Aussteller", "Belegart", "Belegnummer", "Betrag", "Netto", "Steuer", "MwSt",
             "Zahlungsart", "Auftragsnummer", "Kundennummer")
# Überschriften, an denen die Art eines Dokuments sicher zu erkennen ist
DOC_TYPES = {"gutschrift": "Gutschrift", "rechnungskorrektur": "Gutschrift",
             "rechnung": "Rechnung", "invoice": "Rechnung", "quittung": "Quittung",
             "receipt": "Quittung", "lieferschein": "Lieferschein", "mahnung": "Mahnung",
             "zahlungserinnerung": "Mahnung", "angebot": "Angebot", "kontoauszug": "Kontoauszug",
             "auftragsbestätigung": "Auftragsbestätigung", "kaufvertrag": "Kaufvertrag",
             "mietvertrag": "Mietvertrag", "kündigung": "Kündigung", "bescheid": "Bescheid"}
AMOUNT = re.compile(r"(?<![\d.,])(-\s?)?(\d{1,3}(?:\.\d{3})+|\d{1,6})([.,])(\d{2})(?![\d.,]*\d|\s?%)(-)?")
# Vom eindeutigsten zum allgemeinsten Etikett
AMOUNT_LABELS = [re.compile(p, re.IGNORECASE) for p in (
    r"\bzu zahlen|\bzahlbetrag|\bamount (?:due|paid)",
    r"\brechnungsbetrag|\bgesamtbetrag(?!\s+netto)|\bsumme brutto|\bendbetrag",
    r"^\s*(?:summe|gesamt|gesamtsumme|total)\b(?!\s+netto)",
    r"\bbetrag\s+eur\b")]


def _cents(match: tuple) -> int:
    lead, whole, _sep, cents, trail = match
    value = int(whole.replace(".", "")) * 100 + int(cents)
    return -value if lead or trail else value


def _euro(cents: int, currency: str = " EUR") -> str:
    whole = f"{abs(cents) // 100:,}".replace(",", ".")
    return f"{'-' if cents < 0 else ''}{whole},{abs(cents) % 100:02d}{currency}"


def tax_summary(text: str) -> "tuple[int, int, list[int]] | None":
    """Netto, Steuer und Steuersätze aus der Steuertabelle, in Cent.

    Eine Zeile zählt nur, wenn die Steuer rechnerisch zu 7 oder 19 % passt. Die
    Summe aller Zeilen muss außerdem an anderer Stelle im Beleg stehen. So fallen
    verlesene Ziffern und fehlende Zeilen auf.
    """
    rows: dict[int, set[tuple[int, int]]] = {}
    pool: list[int] = []
    for line in text.splitlines():
        amounts = [_cents(m) for m in AMOUNT.findall(line)]
        rest = list(amounts)
        labelled = re.search(r"\b(?:ust|mwst|umsatzsteuer|steuer)\b|%", line, re.IGNORECASE)
        hit = None
        for net, tax in itertools.permutations(amounts, 2):
            rate = next((r for r in (7, 19) if tax and net * tax > 0
                         and abs(net * r / 100 - tax) <= 1), None)
            if not rate or abs(tax) < 5: continue
            if net + tax in amounts:            # Netto, Steuer und Brutto in einer Zeile
                hit = rate, net, tax, [net, tax, net + tax]
                break
            if labelled and len(amounts) == 2:
                hit = rate, net, tax, [net, tax]
        if hit:
            rate, net, tax, used = hit
            rows.setdefault(rate, set()).add((net, tax))
            for value in used: rest.remove(value)
        pool += rest
    if not rows or any(len(found) > 1 for found in rows.values()): return None
    pairs = [next(iter(found)) for found in rows.values()]
    net, tax = sum(p[0] for p in pairs), sum(p[1] for p in pairs)
    total = next((net + tax + d for d in (0, 1, -1) if net + tax + d in pool), None)
    return None if total is None else (net, total - net, sorted(rows))


def find_issuer(text: str) -> str:
    """Firmenname mit Rechtsform, der erste im Beleg. Banken zählen nicht.

    Das erste Wort muss ein zweites Mal vorkommen, etwa in der Internetadresse.
    Verlesene Namen wie «Nuster-Bedarf» fallen dadurch heraus.
    """
    everything = text.casefold()
    form = (r"(?:GmbH|mbH|AG|SE|KG|OHG|UG|GbR|e\.\s?K\.|Ltd\.?|B\.\s?V\.|S\.à r\.l\.)"
            r"(?:\s*&\s*Co\.?\s*(?:KGaA|KG|OHG))?|(?:Stiftung )?& Co\.? KG")
    for line in text.splitlines():
        for part in re.split(r"\s{2,}|[|•·;,:]", line):
            match = re.search(rf"([A-ZÄÖÜ][\wÄÖÜäöüß.&+' -]{{2,45}}?)\s+({form})(?![\w])", part)
            if not match or re.search(r"bank|sparkasse|diba|\d", part[:match.end()], re.IGNORECASE):
                continue
            name = re.sub(r"^(?:Verkauft von|Firma|Fa\.)\s+", "", " ".join(match[0].split()))
            first = re.split(r"[\s-]", name)[0].casefold()
            if len(first) >= 3 and first not in ("stiftung", "service", "bau", "co.") \
                    and everything.count(first) >= 2:
                return name
    return ""


def find_amount(text: str) -> str:
    """Endbetrag aus einer beschrifteten Zeile, sonst leer.

    Die OCR verliest einzelne Ziffern. Der Betrag zählt deshalb nur, wenn er ein
    zweites Mal im Text steht oder Netto und Steuer zusammen ihn ergeben.
    """
    lines = text.splitlines()
    every = [_cents(m) for m in AMOUNT.findall(text)]
    taxed = [[_cents(m) for m in AMOUNT.findall(line)] for line in lines
             if re.search(r"\b(?:ust|mwst|umsatzsteuer)\b", line, re.IGNORECASE)]
    tax_sum = sum(sum(pair) for pair in taxed if len(pair) == 2)
    for label in AMOUNT_LABELS:
        found = {}
        for line in lines:
            match = label.search(line)
            if not match or re.search(r"\boffener\b", line, re.IGNORECASE): continue
            amounts = AMOUNT.findall(line[match.end():])
            if len(amounts) != 1: continue      # mehrere Spalten: nicht raten
            found[_cents(amounts[0])] = " USD" if "$" in line else \
                " EUR" if re.search(r"€|\bEUR\b", text) else ""
        if len(found) > 1: return ""
        for total, currency in found.items():
            sums = {a + b for a, b in itertools.combinations(every, 2)
                    if a * b > 0 and 0.04 < min(abs(a), abs(b)) / max(abs(a), abs(b)) < 0.2}
            if every.count(total) < 2 and total not in sums and not (
                    tax_sum and abs(tax_sum - total) <= 2):
                return ""
            return _euro(total, currency)
    return ""


def document_facts(text: str, stem: str = "") -> dict[str, str]:
    """Was sich aus Text und Dateiname sicher ablesen lässt. Unklares fehlt."""
    facts: dict[str, str] = {}
    # «K-U-N-D-E-N-B-E-L-E-G» zusammenziehen
    plain = re.sub(r"(?<=\b\w)-(?=\w\b)", "", text)
    # Im Dateinamen zählt jedes Wort, im Text nur eine Überschrift für sich.
    words = re.sub(r"[_\W\d]+", " ", stem).casefold().split()
    words += [line.strip(" :*#\t").casefold() for line in plain.splitlines()]
    kind = next((DOC_TYPES[w] for w in words if w in DOC_TYPES), "")
    # «Rechnung: 26-10001-RE» als Überschrift nennt Art und Nummer zugleich.
    headed = re.search(
        rf"^[ \t]*({'|'.join(DOC_TYPES)})[ \t]*(?:nr\.?|#)?[ \t]*[:.]?[ \t]*"
        r"([A-Z0-9][A-Z0-9/-]{4,30})(?=[ \t]{2,}|[ \t]*$)", text, re.IGNORECASE | re.MULTILINE)
    if headed and sum(c.isdigit() for c in headed[2]) < 5: headed = None
    if not kind and headed: kind = DOC_TYPES[headed[1].casefold()]
    if kind: facts["Belegart"] = kind
    number = re.search(
        r"\b(?:rechnung|gutschrift|beleg|invoice)s?[- ]?(?:nr|nummer|number|no)\b\.?[ \t]*[:.]?[ \t]*"
        r"([A-Z0-9][A-Z0-9/-]{4,30})(?![\w/-])", text, re.IGNORECASE)
    if number and sum(c.isdigit() for c in number[1]) >= 5:
        facts["Belegnummer"] = number[1]
    elif headed:
        facts["Belegnummer"] = headed[2]
    if "Belegart" not in facts:
        if re.search(r"kundenbeleg|kassenbon|kassenzettel|bon-?nr|beleg\s+aufbew|kartenzahlung", plain, re.IGNORECASE):
            facts["Belegart"] = "Kassenbon"
        elif re.search(r"\brechnungs?[- ]?(?:nr|nummer)", plain, re.IGNORECASE):
            facts["Belegart"] = "Rechnung"
    taxes = tax_summary(text)
    # Zahlbetrag weicht ab, zum Beispiel durch einen Gutschein: nichts behaupten.
    paid = re.search(r"\b(?:gutschein|abzüglich|anzahlung)\b", text, re.IGNORECASE)
    if taxes and paid and find_amount(text) not in ("", _euro(sum(taxes[:2]))):
        taxes = None
    elif taxes:
        net, tax, _rates = taxes
        facts.update(Betrag=_euro(net + tax), Netto=_euro(net), Steuer=_euro(tax))
    else:
        amount = find_amount(text)
        if amount: facts["Betrag"] = amount
    # Mehrere Marken stehen für die angenommenen Karten, nicht für die benutzte.
    cards = [name for name, pattern in (("girocard", r"\bgirocard\b"), ("Visa", r"\bvisa\b"),
                                        ("Mastercard", r"\bmaster[ \t]*card\b"))
             if re.search(pattern, text, re.IGNORECASE)]
    for pattern, name in ((r"\bpaypal\b", "PayPal"),
                          (r"girocard|\bvisa\b|\bmaster[ \t]*card\b",
                           cards[0] if len(cards) == 1 else "Kartenzahlung"),
                          (r"kartenzahlung|conta[ck]t?less|kontaktlos", "Kartenzahlung"),
                          (r"\blastschrift\b", "Lastschrift"),
                          (r"^\s*(?:bar|barzahlung|gegeben bar)\b", "Barzahlung")):
        if re.search(pattern, text, re.IGNORECASE | re.MULTILINE):
            facts["Zahlungsart"] = name
            break
    rates = {int(r) for r in re.findall(r"(?<![\d.,])(7|19)(?:[.,]00?)?\s?%", text)}
    if taxes: rates = set(taxes[2])
    if rates: facts["MwSt"] = " und ".join(f"{r} %" for r in sorted(rates))
    issuer = find_issuer(text)
    if issuer: facts["Aussteller"] = issuer
    for key, word in (("Auftragsnummer", "Auftrags?"), ("Kundennummer", "Kunden")):
        match = re.search(rf"\b{word}[- ]?(?:Nr|Nummer)\b\.?[ \t]*:?[ \t]*([A-Z0-9][A-Z0-9/-]{{3,20}})(?![\w/-])",
                          text, re.IGNORECASE)
        if match and sum(c.isdigit() for c in match[1]) >= 4: facts[key] = match[1]
    return {key: facts[key] for key in FACT_KEYS if key in facts}


def describe_document(text: str, stem: str, day: "date | None") -> dict[str, Any]:
    """Vorschlag für Titel, Betreff und Stichwörter aus Dateiname, Datum und Text."""
    facts = document_facts(text, stem)
    # Datum und Uhrzeit stehen extra, im Namen würden sie doppelt erscheinen.
    name = re.sub(r"(?<!\d)20\d\d([-_.]?)\d\d\1\d\d(?:[-_ ]\d{6})?(?!\d)"
                  r"|(?<!\d)\d\d\.\d\d\.20\d\d(?!\d)", " ", stem)
    name = re.sub(r"[_\s]+\d{3}$", "", name.rstrip())       # laufende Nummer vom Schnellscan
    name = re.sub(r"[_\s]+|(?<=\s)-|-(?=\s)", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" -.,")
    # Kürzel wie «rgb» groß, sonst nur der erste Buchstabe
    if name.islower(): name = name.upper() if len(name) <= 3 else name[:1].upper() + name[1:]
    kind = facts.get("Belegart", "")
    when = f"{day:%d.%m.%Y}" if day else ""
    number = facts.get("Belegnummer", "")
    label = " ".join(filter(None, [kind, number if number not in name else ""]))
    if name and kind.casefold() in name.casefold(): label = ""
    title = ": ".join(filter(None, [name or facts.get("Aussteller", ""), label])) or "Dokument"
    title += f" vom {when}" if when else ""
    subject = [facts.get("Aussteller", ""),
               (kind or "Dokument") + (f" Nr. {number}" if number else "")
               + (f" vom {when}" if when else "")]
    rates = f"MwSt. {facts['MwSt']}" if "MwSt" in facts else ""
    if "Netto" in facts:
        subject.append(f"Gesamtbetrag {facts['Betrag']} (netto {facts['Netto']}, "
                       f"MwSt. {facts['Steuer']}, Steuersatz {facts['MwSt']})".replace(
                           "Steuersatz", "Steuersätze" if " und " in facts["MwSt"] else "Steuersatz"))
    else:
        subject += [f"Gesamtbetrag {facts['Betrag']}" if "Betrag" in facts else "", rates]
    if "Zahlungsart" in facts:
        subject.append({"Barzahlung": "bar bezahlt", "Kartenzahlung": "mit Karte bezahlt",
                        "Lastschrift": "per Lastschrift"}.get(
                            facts["Zahlungsart"], f"bezahlt mit {facts['Zahlungsart']}"))
    prefix = {"Netto": "netto ", "Steuer": "Steuer ", "MwSt": "MwSt. ",
              "Auftragsnummer": "Auftrag ", "Kundennummer": "Kundennr. "}
    words = [name, *(prefix.get(key, "") + value for key, value in facts.items())]
    if day: words += [when, f"{MONTHS[day.month - 1]} {day.year}"]
    return {"title": title, "subject": ", ".join(filter(None, subject)),
            "keywords": join_keywords(words), "facts": facts}


def join_keywords(words) -> str:
    """Mit Strichpunkt getrennt, weil Beträge ein Komma enthalten. Ohne Doppelte."""
    seen: dict[str, str] = {}
    for word in words:
        word = word.strip()
        if word: seen.setdefault(word.casefold(), word)
    return "; ".join(seen.values())


def split_keywords(text: str) -> list[str]:
    return re.split(r";|,(?!\d)", text)
