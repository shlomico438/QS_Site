"""Extract Hebrew text from a PDF (text layer, with OCR fallback).

Install:  pip install pdfplumber python-bidi pytesseract
          + the Tesseract program with the Hebrew (heb) language data
Run:      python pdf_to_text.py file.pdf          -> writes file.txt
          python pdf_to_text.py file.pdf --raw    -> without the Hebrew order fix
"""


import re
import sys
from pathlib import Path

import pdfplumber
import pytesseract
from bidi.algorithm import get_display

HEBREW = re.compile(r"[\u0590-\u05FF]")
pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"



def fix_line(line: str) -> str:
    # pdfplumber returns characters left to right as drawn, so Hebrew comes out reversed
    return get_display(line, base_dir="R") if HEBREW.search(line) else line


def extract(path: str, raw: bool = False) -> str:
    out = []
    with pdfplumber.open(path) as pdf:
        for number, page in enumerate(pdf.pages, 1):
            text = page.extract_text() or ""
            if len(text.strip()) < 50:  # no usable text layer: OCR the page image
                image = page.to_image(resolution=300).original
                text = pytesseract.image_to_string(image, lang="heb+eng", config="--psm 6")
                method = "ocr"
            else:
                method = "text"
                if not raw:  # OCR output is already in reading order, only this needs fixing
                    text = "\n".join(fix_line(line) for line in text.split("\n"))
            out.append(f"===== page {number} ({method}) =====\n{text}")
    return "\n\n".join(out)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--raw"]
    if len(args) != 1:
        sys.exit("usage: python pdf_to_text.py file.pdf [--raw]")
    source = Path(args[0])
    target = source.with_suffix(".txt")
    target.write_text(extract(str(source), "--raw" in sys.argv), encoding="utf-8-sig")
    print(f"saved: {target}")