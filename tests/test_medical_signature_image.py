import io
import struct
import unittest
import zipfile

from medical_saas import signature_image_pixel_size, sniff_signature_image


def _png_header(width, height):
    return (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
    )


class SignatureImageTests(unittest.TestCase):
    def test_accepts_small_png_and_jpeg(self):
        self.assertEqual(sniff_signature_image(_png_header(40, 20)), "image/png")
        self.assertEqual(sniff_signature_image(b"\xff\xd8\xff\xe0hello"), "image/jpeg")

    def test_rejects_other_files_and_large_images(self):
        self.assertIsNone(sniff_signature_image(b"not an image"))
        self.assertIsNone(sniff_signature_image(_png_header(1, 1) + (b"x" * (200 * 1024))))

    def test_reads_png_pixel_size(self):
        self.assertEqual(signature_image_pixel_size(_png_header(400, 100), "image/png"), (400, 100))

    def test_word_file_includes_signature_picture(self):
        import siteapp

        raw = siteapp._build_rtl_docx(
            ["שלום"],
            signature_image=(_png_header(400, 100), "image/png"),
        )
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            self.assertIn("word/media/signature.png", names)
            document = archive.read("word/document.xml")
            self.assertIn(b'r:embed="rId3"', document)
            self.assertIn(b'xmlns:wp=', document)
            self.assertIn(b'<w:bidi w:val="0"/><w:jc w:val="right"/>', document)
            types = archive.read("[Content_Types].xml")
            self.assertIn(b'Extension="png"', types)

    def test_english_summary_paragraph_aligns_left(self):
        import siteapp

        raw = siteapp._build_rtl_docx(["שלום", "The knee is stable.", "הברך is stable"])
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            document = archive.read("word/document.xml")
        hebrew, english, mixed = document.split(b'<w:p ')[1:]
        self.assertIn(b'<w:bidi w:val="1"/><w:jc w:val="left"/>', hebrew)
        self.assertIn(b'<w:bidi w:val="0"/><w:jc w:val="left"/>', english)
        self.assertIn(b'w:val="en-US"', english)
        self.assertNotIn(b'<w:rtl', english)
        self.assertIn(b'<w:bidi w:val="1"/><w:jc w:val="left"/>', mixed)
        # Mixed Hebrew + Latin: Latin chunk is an LTR run (no w:rtl on that run).
        self.assertIn(b'w:val="en-US"', mixed)

    def test_mixed_hebrew_latin_number_keeps_pipj_ltr_run(self):
        import siteapp

        line = "ולבצע כיפוף של מפרק PIPJ, 10 פעמים בשעה"
        segs = siteapp._docx_split_mixed_bidi_runs(line)
        ltr = [s["text"] for s in segs if s.get("english")]
        self.assertTrue(any("PIPJ" in t and "10" in t for t in ltr), ltr)
        raw = siteapp._build_rtl_docx([line])
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            document = archive.read("word/document.xml").decode("utf-8")
        self.assertIn("PIPJ", document)
        self.assertIn("10", document)
        # LTR run around the acronym+number must not carry w:rtl.
        self.assertRegex(
            document,
            r'<w:lang w:val="en-US"/></w:rPr><w:t[^>]*>PIPJ,\s*10</w:t>',
        )

    def test_summary_export_uses_picture_sent_with_the_request(self):
        import base64
        import siteapp

        png = _png_header(80, 40)
        found = siteapp._signature_image_for_export({
            "isMedical": False,
            "signatureImage": {
                "contentType": "image/png",
                "base64": base64.b64encode(png).decode("ascii"),
            },
        })
        self.assertIsNotNone(found)
        self.assertEqual(found[1], "image/png")
        self.assertTrue(found[0].startswith(b"\x89PNG"))

    def test_word_file_without_picture_stays_plain(self):
        import siteapp

        raw = siteapp._build_rtl_docx(["שלום"])
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertNotIn("word/media/signature.png", archive.namelist())
