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


def payment_request(upi_id: str, payee: str, amount_paise: int, note: str) -> dict:
    """A link that opens any UPI app with the amount filled in, and the same link as a QR."""
    tail = f"&am={amount_paise // 100}.{amount_paise % 100:02}&cu=INR&tn={quote(note, safe='')}"
    head = f"upi://pay?pa={quote(upi_id, safe='@')}&pn="
    # The name is only a label, so shorten it rather than fail to draw the QR.
    name = payee.strip()
    while len(name) > 1 and len(head + quote(name, safe="") + tail) > _QR_BYTES:
        name = name[:-1]
    uri = head + quote(name.strip() or "Shop", safe="") + tail
    try:
        image = qrcode.svg(uri, foreground="#000000", label="UPI payment QR code")
        qr = "data:image/svg+xml;base64," + base64.b64encode(image.encode()).decode()
    except ValueError:
        qr = ""
    return {"upi_id": upi_id, "uri": uri, "qr": qr, "amount_paise": amount_paise}
