"""Rechnungsdaten aus dem Text eines Scans für den E-Rechnungs-Editor vorbereiten.

Alles hier ist ein Vorschlag, den der Mensch bestätigt. Was sich prüfen lässt,
wird geprüft: IBAN und USt-IdNr. über Prüfziffern, Positionen über Menge mal
Preis, die Summe gegen die Steuertabelle der Rechnung.
"""
from datetime import date
from typing import Any
import re

from document_text import AMOUNT, _cents, _euro, document_facts, find_amount, tax_summary

SEP = re.compile(r"\s{2,}|\s*[|{}•·;]\s*|,\s+")
LEGAL = re.compile(r"(?:\b(?:GmbH|mbH|AG|KG|OHG|UG|GbR|SE)\b|\be\.\s?K\.)")
ZIP_CITY = re.compile(r"(?<![\d-])(?:D\s?-\s?)?(\d{5})[\s|]+([A-ZÄÖÜ][A-Za-zÄÖÜäöüß.-]+(?: (?:am|an der|im|bei|a\.) ?[A-ZÄÖÜ][\wäöüß]+)?)")
STREET = re.compile(r"^[A-ZÄÖÜ][\w ÄÖÜäöüß.-]{2,40}?\s?\d{1,4}\s?[a-zA-Z]?(?:\s?-\s?\d{1,4})?$")
DAY = r"(\d{1,2})[.\-/]\s?(\d{1,2})[.\-/]\s?(20\d\d)"
MAIL = r"[A-Za-z][\w.+-]*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[a-z]{2,6}\b"
# Zeilen mit Summen sind keine Positionen
SUM_WORDS = re.compile(r"summe|gesamt|netto|brutto|mwst|ust\b|umsatzsteuer|übertrag|rechnungsbetrag"
                       r"|zahlbetrag|gegeben|zurück|rabatt gesamt|mastercard|visa|\bbar\b|warenwert", re.IGNORECASE)
UNIT = (r"(?:Stück|Stck|Stk|St|Kart(?:on)?|Karton|Kiste|Ki|Eimer|Kanister|Dose|Packung|Pack|Pck|Pkg|Paket"
        r"|Set|Tray|Beutel|Btl|Sack|Flasche|Fl|Rolle|Glas|kg|g|l|Liter|Std|Stunden?|h|Tage?|x|ME|EA|PO|AK)")


def valid_iban(value: str) -> bool:
    value = re.sub(r"\s", "", value).upper()
    if not re.fullmatch(r"DE\d{20}", value): return False
    return int("".join(str(int(c, 36)) for c in value[4:] + value[:4])) % 97 == 1


def valid_german_vat(value: str) -> bool:
    """Prüfziffer der deutschen USt-IdNr. (ISO 7064, MOD 11,10)."""
    if not re.fullmatch(r"DE[1-9]\d{8}", value): return False
    product = 10
    for digit in value[2:10]:
        total = (int(digit) + product) % 10 or 10
        product = 2 * total % 11
    return (11 - product) % 10 == int(value[10])


def find_ibans(text: str) -> set[str]:
    """Deutsche IBANs mit gültiger Prüfziffer. Typische Lesefehler werden probiert."""
    found = set()
    for match in re.finditer(r"\bDE\s?[\dSOBIl]{2}(?:\s?[\dSOBIl]{4}){4}\s?[\dSOBIl]{2}(?![\dA-Za-z])", text):
        digits = re.sub(r"\s", "", match[0])[2:].translate(str.maketrans("SOBIl", "50811"))
        if valid_iban("DE" + digits): found.add("DE" + digits)
    return found


def _vote(pattern: str, readings: list[str], key=lambda value: value) -> str:
    """Der Wert, den die meisten Durchgänge gelesen haben. Bei Gleichstand keiner.

    Gibt es mehrere Durchgänge, genügt eine einzelne Lesung nicht.
    """
    votes: dict[str, set[int]] = {}
    forms: dict[str, list[str]] = {}
    for number, text in enumerate(readings):
        for match in re.findall(pattern, text):
            value = " ".join(match.split())
            if not key(value): continue
            votes.setdefault(key(value), set()).add(number)
            forms.setdefault(key(value), []).append(value)
    ranked = sorted(votes, key=lambda k: len(votes[k]), reverse=True)
    if not ranked or len(votes[ranked[0]]) < min(2, len(readings)): return ""
    if len(ranked) > 1 and len(votes[ranked[0]]) == len(votes[ranked[1]]): return ""
    return max(forms[ranked[0]], key=forms[ranked[0]].count)


def _phone_key(value: str) -> str:
    """Nur Ziffern, +49 (0) 234 und 0234 gelten als gleich."""
    digits = re.sub(r"\D", "", re.sub(r"\(0\)", "", value))
    digits = re.sub(r"^(?:00)?49(?=\d{7})", "", digits).lstrip("0")
    return digits if 6 <= len(digits) <= 12 else ""


def _iso(match: "re.Match | None") -> str:
    if not match: return ""
    try:
        return date(int(match[3]), int(match[2]), int(match[1])).isoformat()
    except ValueError:
        return ""


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[_|]+", " ", text)).strip(" -.,:;_'‚`")


def find_items(text: str, default_rate: "int | None" = None) -> list[dict[str, Any]]:
    """Positionen, bei denen Menge mal Einzelpreis den Gesamtpreis ergibt."""
    items = []
    for line in text.splitlines():
        if SUM_WORDS.search(line): continue
        found = list(AMOUNT.finditer(line))
        if len(found) < 2 or not re.search(r"[A-Za-zÄÖÜäöü]{3}", line): continue
        price_at, total_at = found[-2], found[-1]
        if re.search(r"[A-Za-zÄÖÜäöüß]{3}", line[price_at.end():total_at.start()]): continue
        price, total = (_cents(m.groups(default="")) for m in (price_at, total_at))
        if price <= 0 or total <= 0: continue
        before = line[:price_at.start()]
        fits = [m for m in re.finditer(r"(?<![\w.,/-])(\d{1,5}(?:,\d{1,3})?)(?![\w,/-]|\s?%)", before)
                if abs(float(m[1].replace(",", ".")) * price - total) < 1
                # Netto 15,32 und Steuer 1,07 ergeben zufällig auch als Produkt 16,39.
                and round(float(m[1].replace(",", ".")) * 100) + price != total]
        # Eine Menge mit Einheit ist eindeutiger als eine Positionsnummer.
        fits.sort(key=lambda m: (bool(re.match(rf"\s*{UNIT}\b", before[m.end():], re.IGNORECASE)), m.start()))
        if fits:
            qty_at = fits[-1]
            quantity = qty_at[1]
            unit = re.match(rf"\s*({UNIT})\b\.?", before[qty_at.end():], re.IGNORECASE)
            end = qty_at.end() + (unit.end() if unit else 0)
            before = before[:qty_at.start()] + "   " + before[end:]
        elif total % price == 0 and total // price < 1000:
            quantity = str(total // price)      # Menge verlesen, rechnerisch aber eindeutig
        else:
            continue
        rate = re.search(r"(?<![\d,])(\d{1,2})(?:[.,]0{1,2})?\s?%", line[max(0, price_at.start() - 25):])
        parts = [_clean(re.sub(r"\s\d{1,2}(?:,0+)?\s?%\s*$", "", p)) for p in re.split(r"\s{2,}", before)]
        name = max(parts, key=lambda p: sum(c.isalpha() for c in p), default="")
        # Position und Artikelnummer vor dem Namen gehören nicht zur Bezeichnung.
        name = re.sub(r"^(?:\d{1,3}\s+)?(?:(?=\w*\d)[\w-]{3,}\s+)?(?=[A-ZÄÖÜa-zäöü])", "", name)
        if sum(c.isalpha() for c in name) < 3: continue
        items.append({"desc": name, "qty": f"{float(quantity.replace(',', '.')):g}", "unit": "C62",
                      "price": f"{price / 100:.2f}",
                      "rate": int(rate[1]) if rate and int(rate[1]) in (0, 7, 19) else default_rate,
                      "total": total})
    return items


def check_items(items: list[dict[str, Any]], text: str) -> tuple[bool, str]:
    """Vergleicht Positionen mit Netto und Steuer der Rechnung. Wandelt Bruttopreise um."""
    taxes, amount = tax_summary(text), find_amount(text)
    if not items:
        return False, "Es wurden keine Positionen sicher erkannt. Bitte aus dem Scan übertragen."
    if any(item["rate"] is None for item in items):
        return False, "Bei mindestens einer Position ist der Steuersatz unklar. Bitte ergänzen."

    def sums():
        groups: dict[int, int] = {}
        for item in items: groups[item["rate"]] = groups.get(item["rate"], 0) + item["total"]
        return sum(groups.values()), sum(int(n * r / 100 + 0.5) for r, n in groups.items())

    net, tax = sums()
    gross = sum(taxes[:2]) if taxes else None
    if gross is None and amount:
        gross = _cents(AMOUNT.search(amount).groups(default=""))
    if gross is None and net + tax in {_cents(m) for m in AMOUNT.findall(text)}:
        gross = net + tax                       # der errechnete Endbetrag steht so im Beleg
    if gross is None:
        return False, f"Positionen ergeben {_euro(net + tax)} brutto. Der Endbetrag war nicht sicher lesbar, bitte vergleichen."
    if net == gross and tax:                    # Kassenbon: Preise enthalten die Steuer
        for item in items:
            item["total"] = round(item["total"] / (1 + item["rate"] / 100))
            item["price"] = f"{item['total'] / 100 / float(item['qty']):.6f}".rstrip("0").rstrip(".")
        net, tax = sums()
    if abs(net + tax - gross) <= 1 and (not taxes or abs(net - taxes[0]) <= 1):
        note = "" if net + tax == gross else " Es bleibt ein Rundungsunterschied von 1 Cent."
        return not note, f"Positionen und Endbetrag stimmen überein: {_euro(net + tax)}.{note}"
    return False, (f"Positionen ergeben {_euro(net + tax)}, die Rechnung nennt {_euro(gross)}. "
                   "Es fehlt eine Position oder ein Wert ist verlesen.")


def _seller_address(text: str) -> dict[str, str]:
    """Absenderzeile oder Fußzeile: Firma, Straße, PLZ und Ort beieinander."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        legal = LEGAL.search(line)
        if not legal or re.search(r"bank\b|sparkasse", line[:legal.end()], re.IGNORECASE): continue
        parts = [_clean(p) for p in SEP.split(line)]
        at = next((k for k, p in enumerate(parts) if LEGAL.search(p)), None)
        if at is None: continue
        result = {"from": parts[at]}
        # Entweder in derselben Zeile oder in den nächsten drei darunter
        for rest in ([line[legal.end():]], lines[i + 1:i + 4]):
            joined = "   ".join(rest)
            place = ZIP_CITY.search(joined)
            street = next((p for p in map(_clean, SEP.split(joined)) if STREET.match(p)
                           and not ZIP_CITY.match(p)), "")
            if place and street:
                return {**result, "fromStreet": street, "fromZip": place[1], "fromCity": place[2]}
    return {}


def _buyer_address(text: str, seller: dict[str, str]) -> dict[str, str]:
    """Anschriftenfeld: Zeilen über einer allein stehenden Zeile mit PLZ und Ort."""
    lines = [line for line in text.splitlines() if line.strip()][:45]
    for i, line in enumerate(lines):
        place = ZIP_CITY.search(line)
        if not place or LEGAL.search(line) or place.start() > 45: continue
        column = place.start()
        above, skipped = [], 0
        for previous in reversed(lines[max(0, i - 6):i]):
            part = next((m for m in re.finditer(r"\S+(?: \S+)*", previous)
                         if abs(m.start() - column) <= 9), None)
            if not part:                        # Zeile gehört zur Spalte daneben
                skipped += 1
                if skipped > 2: break
                continue
            above.append(_clean(part[0]))
        if len(above) < 2 or not STREET.match(above[0].title()): continue
        names = []
        for name in above[1:]:
            if LEGAL.search(name) or ZIP_CITY.search(name) or re.search(r"\d{3}|rechnung", name, re.IGNORECASE): break
            if name.casefold() not in ("herr", "herrn", "frau", "firma", "an"): names.append(name)
        if not names or place[1] == seller.get("fromZip") and above[0] == seller.get("fromStreet"): continue
        return {"to": ", ".join(reversed(names[:3])), "toStreet": above[0],
                "toZip": place[1], "toCity": place[2].title() if place[2].isupper() else place[2]}
    return {}


def read_invoice(text: str, footers: "list[str] | tuple" = ()) -> dict[str, Any]:
    """Felder und Positionen für den Editor, dazu Hinweise für die Prüfung.

    footers sind weitere Lesungen der Fußzeile. Über Angaben ohne Prüfziffer
    stimmen alle Lesungen ab.
    """
    readings = [text, *footers]
    everything = "\n".join(readings)
    facts = document_facts(text)
    fields: dict[str, str] = {}
    if "Belegnummer" in facts: fields["num"] = facts["Belegnummer"]
    day = (_iso(re.search(rf"(?:Rechnungs|Beleg)datum\D{{0,20}}{DAY}", text, re.IGNORECASE))
           or _iso(re.search(rf"\bDatum\D{{0,12}}{DAY}", text, re.IGNORECASE))
           or _iso(re.search(rf"[A-ZÄÖÜ][a-zäöüß]+, (?:den )?{DAY}", text))
           or _iso(re.search(DAY, text)))
    if day: fields["date"] = day
    service = _iso(re.search(rf"(?:Liefer|Leistungs)(?:ung|datum|tag)\D{{0,30}}{DAY}", text, re.IGNORECASE))
    if service and (not day or service <= day): fields["serviceDate"] = service

    seller = _seller_address(text)
    fields.update(seller)
    if "from" not in fields and "Aussteller" in facts: fields["from"] = facts["Aussteller"]
    fields.update(_buyer_address(text, seller))

    ibans = find_ibans(everything)
    if len(ibans) == 1:
        fields["iban"] = ibans.pop()
        # Die BIC hat keine Prüfziffer und ist neben der IBAN entbehrlich.
    vats = {re.sub(r"\s", "", m) for m in re.findall(r"\bDE\s?\d{3}\s?\d{3}\s?\d{3}(?!\s?\d)", everything)}
    vats = {vat for vat in vats if valid_german_vat(vat)}
    if len(vats) == 1: fields["vatId"] = vats.pop()
    tax_no = _vote(r"(?i:Steuer\W?\s?(?:n[ru]|nummer))\w?\W{0,5}(\d{2,3}/\d{3,4}/\d{4,5})(?!\d)", readings)
    if tax_no: fields["taxNo"] = tax_no
    mail = _vote(MAIL, readings, str.lower)
    if mail: fields["fromMail"] = mail.lower()
    phone = _vote(r"(?:\bTel(?:efon)?|(?<=[|\s])T(?=\s*\+))[^\w+(]{0,4}(?:Nr\.?)?[^\w+(]{0,4}"
                  r"(\+?\(?\d[\d ()/.-]{6,24}\d)", readings, _phone_key)
    if phone: fields["fromPhone"] = " ".join(re.sub(r"[^\d+()/ -]|(?<=\d)-(?=\.)", " ", phone).split())
    court = _vote(r"Amtsgericht\s+([A-ZÄÖÜ][a-zäöüß]+)", readings)
    number = _vote(r"\b(HR[AB][\s-]*\d{2,6})\b", readings, lambda v: re.sub(r"\W", "", v))
    if court and number: fields["register"] = f"Amtsgericht {court} {number.replace('-', ' ')}"
    boss = _vote(r"Geschäftsführ(?:er(?:in)?|ung)\W{0,3}([A-ZÄÖÜ][a-zäöüß]+(?:[ -](?!Bank|Steuer|Amts|Sitz|Tel)[A-ZÄÖÜ][a-zäöüß]+){1,3})", readings)
    if boss: fields["managers"] = boss

    taxes = tax_summary(text)
    rates = taxes[2] if taxes else []
    items = find_items(text, rates[0] if len(rates) == 1 else None)
    checked, note = check_items(items, text)
    paid = facts.get("Zahlungsart", "")
    if paid == "Barzahlung":
        fields["paymentMeans"] = "10"
    elif paid in ("Kartenzahlung", "Mastercard", "Visa", "girocard"):
        fields["paymentMeans"] = "48"
        card = re.search(r"[*xX#]{4,}[\s*xX#]*(\d{4})(?!\d)", text)
        if card: fields["cardLast4"] = card[1]
    if paid or re.search(r"zahlbar\s+(?:sofort|nach\s+erhalt)|sofort\s+(?:fällig|zahlbar)", text, re.IGNORECASE):
        fields["due"] = "0"
    for item in items:
        item.pop("total")
        if item["rate"] is None: item["rate"] = ""
    return {"fields": fields, "items": items, "checked": checked, "note": note}


# ── Bekannte Firmen ──────────────────────────────────────────────────────────
SELLER = ("from", "fromStreet", "fromZip", "fromCity", "fromCountry", "fromMail", "fromPhone",
          "vatId", "taxNo", "iban", "bic", "register", "managers")
BUYER = ("to", "toStreet", "toZip", "toCity", "toCountry", "toMail", "toVatId", "buyerRef")
# Eigene Angaben: Feld als Empfänger und dasselbe Feld als Absender
OWN = {"to": "from", "toStreet": "fromStreet", "toZip": "fromZip", "toCity": "fromCity",
       "toCountry": "fromCountry", "toMail": "fromMail", "toVatId": "vatId"}


def _key(value: str) -> str:
    return re.sub(r"[\W_]+", "", value).casefold()


def complete_from_known(result: dict[str, Any], text: str, known: dict[str, list[dict[str, str]]]) -> list[str]:
    """Ergänzt Angaben bestätigter Firmen. Gibt deren Namen zurück.

    Erkannt wird eine Firma am Namen oder an IBAN, USt-IdNr. oder E-Mail im Text.
    Die bestätigten Angaben haben Vorrang vor der OCR. Eine andere IBAN auf der
    Rechnung bleibt stehen, sie kann eine neue Bankverbindung sein.
    """
    fields, page, used = result["fields"], _key(text), []
    for side, name, marks in (("sellers", "from", ("iban", "vatId", "fromMail")),
                              ("buyers", "to", ("toMail", "toVatId"))):
        for entry in known.get(side, []):
            same = _key(entry.get(name, "")) and _key(entry[name]) == _key(fields.get(name, ""))
            if not same and not any(_key(entry.get(m, "")) and _key(entry[m]) in page for m in marks):
                continue
            iban, boss = fields.get("iban", ""), fields.get("managers", "")
            fields.update({k: value for k, value in entry.items() if value})
            if side == "sellers" and iban and iban != entry.get("iban"):
                fields["iban"] = iban
                fields["bic"] = ""
            if side == "sellers" and boss: fields["managers"] = boss    # wechselt mit der Zeit
            used.append(entry[name])
            break
    return used


def fill_own(fields: dict[str, str], text: str, own: dict[str, str], kind: str) -> str:
    """Eigene Angaben einsetzen: als Empfänger, bei eigenen Rechnungen als Absender.

    Gibt einen Hinweis zurück, wenn auf der Rechnung eine andere Anschrift steht.
    """
    if not own: return ""
    issued = kind == "own"
    mail, vat = own.get("toMail", "").casefold(), own.get("toVatId", "")
    # Eigene E-Mail und USt-IdNr. dürfen nicht bei der anderen Firma landen.
    other_mail, other_vat = ("toMail", "toVatId") if issued else ("fromMail", "vatId")
    if mail and fields.get(other_mail, "").casefold() == mail: fields[other_mail] = ""
    if vat and fields.get(other_vat) == vat: fields[other_vat] = ""
    if not fields.get(other_mail):
        found = {m.lower() for m in re.findall(MAIL, text)} - {mail}
        if len(found) == 1: fields[other_mail] = found.pop()
    street, place = ("fromStreet", "fromZip") if issued else ("toStreet", "toZip")
    printed = [fields.get(k, "") for k in ((OWN["to"] if issued else "to"), street, place)]

    def same(value):
        return re.sub(r"stra(?:ss|ß)e", "str", value.casefold()).translate(str.maketrans("", "", " .-,"))
    differs = printed[1] and (same(printed[1]) != same(own.get("toStreet", "")) or printed[2] != own.get("toZip"))
    for key, seller_key in OWN.items():
        if own.get(key): fields[seller_key if issued else key] = own[key]
    return ("Deine Angaben sind eingesetzt. Auf der Rechnung steht: " + ", ".join(filter(None, printed)) + "."
            if differs else "")


def remember(known: dict[str, Any], draft: dict[str, Any], kind: str = "") -> dict[str, Any]:
    """Firmen einer geprüften Rechnung vorn einsortieren, höchstens 200 je Seite.

    kind "received" oder "own" sagt, auf welcher Seite die eigenen Angaben stehen.
    """
    own = known.get("own")
    result: dict[str, Any] = {"own": dict(own) if isinstance(own, dict) else {}}
    if kind in ("received", "own"):
        mine = {k: str(draft.get(k if kind == "received" else s) or "").strip()[:300] for k, s in OWN.items()}
        if mine["to"]: result["own"].update({k: value for k, value in mine.items() if value})
    for side, keys, name in (("sellers", SELLER, "from"), ("buyers", BUYER, "to")):
        entries = [e for e in known.get(side, []) if isinstance(e, dict)]
        entry = {k: str(draft.get(k) or "").strip()[:300] for k in keys}
        if _key(entry[name]):
            entries = [entry] + [e for e in entries if _key(e.get(name, "")) != _key(entry[name])]
        result[side] = entries[:200]
    return result
