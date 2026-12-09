import json
import os
import unittest

import siteapp


class MedicalTermGlossaryTests(unittest.TestCase):
    def test_fixes_kifuf_fingers_phrase(self):
        text = "בבדיקה: קיפוף אצבעות מוגבל בצד שמאל."
        out = siteapp._apply_medical_term_glossary(text)
        self.assertIn("כיפוף אצבעות", out)
        self.assertNotIn("קיפוף אצבעות", out)

    def test_fixes_mekufafim_to_mekhofefim(self):
        text = "גידים מקופפים של האצבעות."
        out = siteapp._apply_medical_term_glossary(text)
        self.assertEqual(out, "גידים מכופפים של האצבעות.")
        self.assertEqual(
            siteapp._apply_medical_term_glossary("גיד מקופף"),
            "גיד מכופף",
        )

    def test_does_not_rewrite_kyphosis(self):
        text = "קיפוזיס תורקלי קל."
        self.assertEqual(siteapp._apply_medical_term_glossary(text), text)

    def test_fixes_right_side_nun_mem_swap(self):
        text = "כאב בינמית של היד."
        out = siteapp._apply_medical_term_glossary(text)
        self.assertIn("בימנית", out)
        self.assertNotIn("ינמית", out)
        self.assertEqual(
            siteapp._apply_medical_term_glossary("הצד הינמית"),
            "הצד הימנית",
        )

    def test_fixes_ointment_spelling(self):
        text = "למרוח משכה פעמיים ביום."
        out = siteapp._apply_medical_term_glossary(text)
        self.assertEqual(out, "למרוח משחה פעמיים ביום.")
        self.assertEqual(
            siteapp._apply_medical_term_glossary("משך הטיפול שבועיים"),
            "משך הטיפול שבועיים",
        )

    def test_fixes_blood_tests_phrase(self):
        text = "להפנות לבדיקות אדם."
        out = siteapp._apply_medical_term_glossary(text)
        self.assertEqual(out, "להפנות לבדיקות הדם.")
        self.assertEqual(
            siteapp._apply_medical_term_glossary("המטופל אדם הגיע לבדיקה"),
            "המטופל אדם הגיע לבדיקה",
        )

    def test_fixes_pharynx_heh_for_ayin(self):
        text = "אדמומיות בלאה."
        out = siteapp._apply_medical_term_glossary(text)
        self.assertEqual(out, "אדמומיות בלוע.")
        self.assertEqual(
            siteapp._apply_medical_term_glossary("לאה אדום"),
            "לוע אדום",
        )

    def test_fixes_dignosis_typo(self):
        text = "DIGNOSIS: PENETRATING FOREIGN BODY IN LEFT HAND"
        out = siteapp._apply_medical_term_glossary(text)
        self.assertTrue(out.startswith("DIAGNOSIS:"))
        self.assertNotIn("DIGNOSIS", out)
        self.assertEqual(
            siteapp._apply_medical_term_glossary("the dignosis was clear"),
            "the diagnosis was clear",
        )

    def test_fixes_orthopedics_spelling(self):
        text = "הופנה לאורטופדיה ולפיזיוטרפיה."
        out = siteapp._apply_medical_term_glossary(text)
        self.assertIn("אורתופדיה", out)
        self.assertIn("פיזיותרפיה", out)
        self.assertNotIn("אורטופדיה", out)
        self.assertNotIn("פיזיוטרפיה", out)
        self.assertIn("לאורתופדיה", out)
        self.assertIn("ולפיזיותרפיה", out)

    def test_summary_from_parsed_applies_glossary(self):
        parsed = {
            "chief_complaint": "כאבים עם קיפוף אצבעות.",
            "examination_transcript": "ROM: קיפוף אצבעות מוגבל.",
            "patient_recommendations": "המשך פיזיוטרפיה.",
        }
        out = siteapp._medical_summary_from_parsed(parsed, want_hebrew=True)
        self.assertIn("כיפוף אצבעות", out["medical_chief_complaint"])
        self.assertIn("כיפוף אצבעות", out["medical_examination_transcript"])
        self.assertIn("פיזיותרפיה", out["medical_patient_recommendations"])

    def test_format_dict_applies_to_clean_transcript(self):
        payload = {
            "clean_transcript": "יש קיפוף אצבעות.",
            "overview": "קיפוף אצבעות",
            "key_points": ["קיפוף ברך"],
            "medical_chief_complaint": "קיפוף אצבעות",
            "medical_examination_transcript": "",
            "medical_patient_recommendations": "",
        }
        out = siteapp._apply_medical_term_glossary_format_dict(payload)
        self.assertEqual(out["clean_transcript"], "יש כיפוף אצבעות.")
        self.assertEqual(out["overview"], "כיפוף אצבעות")
        self.assertEqual(out["key_points"], ["כיפוף ברך"])
        self.assertEqual(out["medical_chief_complaint"], "כיפוף אצבעות")

    def test_composes_hebrew_numbers_without_pair_list(self):
        convert = siteapp._apply_medical_term_glossary
        self.assertEqual(convert("עשרים וחמש"), "25")
        self.assertEqual(convert("שמונה עשרה"), "18")
        self.assertEqual(convert("אחת עשרה"), "11")
        self.assertEqual(convert("עשרה"), "10")
        self.assertEqual(convert("חמש מיליגרם"), "5 מיליגרם")
        self.assertEqual(convert("מאה עשרים וחמש"), "125")
        self.assertEqual(convert("שלוש מאות עשרים וחמש"), "325")
        self.assertEqual(convert("אלף"), "1000")
        self.assertEqual(convert("אלף עשרים וחמש"), "1025")
        self.assertEqual(convert("שלוש אלפים"), "3000")
        self.assertEqual(convert("חמשת אלפים"), "5000")
        self.assertEqual(convert("אלפיים וחמש"), "2005")
        self.assertEqual(convert("שמונה-עשרה"), "18")
        self.assertEqual(convert("מינון 25 מ\"ג"), "מינון 25 מ\"ג")
        self.assertEqual(convert("שלושת הילדים"), "שלושת הילדים")

    def test_glossary_and_numbers_apply_together(self):
        out = siteapp._apply_medical_term_glossary("מינון עשרים וחמש, למרוח משכה.")
        self.assertEqual(out, "מינון 25, למרוח משחה.")

    def test_env_glossary_extends_pairs(self):
        prev = os.environ.get("MEDICAL_TERM_GLOSSARY")
        try:
            os.environ["MEDICAL_TERM_GLOSSARY"] = json.dumps(
                {"טסטמונח": "מונח בדיקה"}
            )
            out = siteapp._apply_medical_term_glossary("נמצא טסטמונח בבדיקה")
            self.assertIn("מונח בדיקה", out)
            self.assertNotIn("טסטמונח", out)
        finally:
            if prev is None:
                os.environ.pop("MEDICAL_TERM_GLOSSARY", None)
            else:
                os.environ["MEDICAL_TERM_GLOSSARY"] = prev


if __name__ == "__main__":
    unittest.main()
