"""Black out identifying details on PDF pages, saved as images. Runs locally.

Run:  python redact_pdf.py file.pdf "first name" "last name" 012345678
Pass every name, ID or phone number you know for this patient.
"""
import difflib
import re
import sys
from pathlib import Path

import pdfplumber
import pytesseract
from PIL import ImageDraw

# Windows, if Tesseract is not on PATH:
# pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

# A line containing one of these is blacked out completely
LABELS = ["ת.ז", "תז:", "שם המטופל", "שם החולה", "כתובת", "טלפון", "נייד", "תאריך לידה", "רופא מפנה"]


def clean(word):
    return re.sub(r"[^\w]", "", word).lower()


def is_secret(word, secrets):
    word = clean(word)
    for secret in secrets:
        if secret.isdigit():  # IDs are often printed without the leading zero
            if secret.lstrip("0") in word:
                return True
        elif len(word) >= 2 and (secret in word or
                                 difflib.SequenceMatcher(None, word, secret).ratio() >= 0.75):
            return True
    # any other 8-9 digit number or phone-like number
    return bool(re.fullmatch(r"\d{8,9}|0\d{9}", word))


def redact(image, secrets):
    data = pytesseract.image_to_data(image, lang="heb+eng", output_type=pytesseract.Output.DICT)
    lines = {}
    for i, text in enumerate(data["text"]):
        if text.strip():
            key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
            box = (data["left"][i], data["top"][i],
                   data["left"][i] + data["width"][i], data["top"][i] + data["height"][i])
            lines.setdefault(key, []).append((text, box))
    draw, count = ImageDraw.Draw(image), 0
    for words in lines.values():
        line = " ".join(text for text, _ in words)
        whole_line = any(label in line for label in LABELS)
        for text, (x0, y0, x1, y1) in words:
            if whole_line or is_secret(text, secrets):
                draw.rectangle([x0 - 6, y0 - 6, x1 + 6, y1 + 6], fill="black")
                count += 1
    return count


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit('usage: python redact_pdf.py file.pdf "name" "surname" 012345678')
    source = Path(sys.argv[1])
    secrets = [clean(part) for arg in sys.argv[2:] for part in arg.split()]
    with pdfplumber.open(source) as pdf:
        for n, page in enumerate(pdf.pages, 1):
            image = page.to_image(resolution=300).original.convert("RGB")
            count = redact(image, secrets)
            target = Path(f"{source.stem}_redacted{n}.png")
            image.save(target)
            print(f"{target}: {count} words blacked out" + ("  <-- CHECK" if not count else ""))