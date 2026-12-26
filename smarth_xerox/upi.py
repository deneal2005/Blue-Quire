"""UPI payment requests that go straight to the payee's own UPI ID.

There is no gateway and no callback, so nothing here can prove a payment.
Whoever owns the UPI ID checks their own app and records what arrived.
"""
from __future__ import annotations

import base64
import re
from urllib.parse import quote

from . import qrcode

_UPI_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{1,48}@[A-Za-z][A-Za-z0-9]{1,30}")
_QR_BYTES = 106  # the most the built-in QR encoder can hold


def clean_upi_id(value) -> str:
    """Return a tidy UPI ID, or an empty string when UPI is switched off."""
    if not isinstance(value, str):
        raise ValueError("Enter a valid UPI ID, for example shopname@okaxis.")
    text = value.strip()
    if text and (len(text) > 50 or not _UPI_ID.fullmatch(text)):
        raise ValueError("Enter a valid UPI ID, for example shopname@okaxis.")
    return text


def payment_request(upi_id: str, payee: str, amount_paise: int, note: str, txn_ref: str = "") -> dict:
    """A link that opens any UPI app with the amount filled in, and the same link as a QR."""
    clean_ref = re.sub(r"[^A-Za-z0-9._-]", "", txn_ref.strip())[:35]
    ref_part = f"&tr={quote(clean_ref, safe='')}" if clean_ref else ""
    tail = f"&am={amount_paise // 100}.{amount_paise % 100:02}&cu=INR&tn={quote(note, safe='')}"
    head = f"upi://pay?pa={quote(upi_id, safe='@')}&pn="
    # Include tr when the shortened merchant label still keeps the URI within QR capacity.
    use_ref = len(head + "Shop" + ref_part + tail) <= _QR_BYTES
    full_tail = (ref_part + tail) if use_ref else tail
    name = payee.strip()
    while len(name) > 1 and len(head + quote(name, safe="") + full_tail) > _QR_BYTES:
        name = name[:-1]
    uri = head + quote(name.strip() or "Shop", safe="") + full_tail
    try:
        image = qrcode.svg(uri, foreground="#000000", label="UPI payment QR code")
        qr = "data:image/svg+xml;base64," + base64.b64encode(image.encode()).decode()
    except ValueError:
        qr = ""
    return {"upi_id": upi_id, "uri": uri, "qr": qr, "amount_paise": amount_paise, "txn_ref": clean_ref}
