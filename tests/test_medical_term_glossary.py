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
        plain = out.replace("\u200e", "").replace("\u202A", "").replace("\u202C", "")
        self.assertTrue(plain.startswith("DIAGNOSIS:"))
        self.assertNotIn("DIGNOSIS", out)
        self.assertEqual(
            siteapp._apply_medical_term_glossary("the dignosis was clear"),
            "the diagnosis was clear",
        )

    def test_normalizes_leading_colon_on_diagnosis(self):
        out = siteapp._normalize_diagnosis_label_colon(":DIAGNOSIS RIGHT CTS")
        self.assertIn("DIAGNOSIS:", out.replace("\u202A", "").replace("\u202C", "").replace("\u200e", ""))
        self.assertFalse(out.lstrip("\u202A\u200e").startswith(":"))
        self.assertIn("RIGHT CTS", out)
        joined = siteapp._normalize_diagnosis_label_colon(":DIAGNOSIS\nSOFT ISSUE MALLET, LEFT MIDDLE DIGIT")
        self.assertIn("SOFT ISSUE MALLET", joined)
        self.assertNotIn("\nSOFT", joined)

    def test_joins_age_gender_one_line(self):
        self.assertEqual(
            siteapp._join_age_gender_one_line("בת\n47\nכאב"),
            "בת 47\nכאב",
        )

    def test_protects_pipj_number_span_as_ltr(self):
        out = siteapp._apply_medical_term_glossary(
            "ולבצע כיפוף של מפרק PIPJ עשר פעמים בשעה"
        )
        self.assertIn("\u202APIPJ", out)
        self.assertIn("10", out)
        self.assertIn("\u202C", out)
        # Acronym and number stay inside one LTR embedding.
        self.assertRegex(out, r"\u202APIPJ(?:\s*,?\s*)?10\u202C")

    def test_dedupes_inline_avchana_when_diagnosis_block_present(self):
        chief = (
            "בבדיקה ממצאים.\n"
            "האבחנה שנמסרה : soft tissue mallet, left middle digit. "
            "ממליץ סד חדש המקבע את DIPJ."
        )
        exam = "DIAGNOSIS: SOFT TISSUE MALLET, LEFT MIDDLE DIGIT"
        rec = "**המלצות**\nמעקב."
        chief2, exam2, rec2 = siteapp._dedupe_narrative_diagnosis_vs_block(chief, exam, rec)
        self.assertNotIn("האבחנה", chief2)
        self.assertIn("ממליץ סד חדש", chief2)
        self.assertIn("DIAGNOSIS:", exam2.replace("\u202A", "").replace("\u202C", ""))
        self.assertIn("מעקב", rec2)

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
        self.assertEqual(convert("שלושת אלפים, חמישים וארבע"), "3054")
        self.assertEqual(convert("שלושת אלף חמישים וארבע"), "3054")
        self.assertEqual(convert("שְׁלוֹשֶׁת אֲלָפִים וַחֲמִישִּׁים וְאַרְבַּע"), "3054")
        self.assertEqual(convert("שלוש מאות חמישים וארבע"), "354")
        self.assertEqual(convert("ארבע מאות ארבעים וארבע"), "444")

    def test_restores_numbers_the_model_rewrote(self):
        restore = siteapp._restore_rewritten_numbers
        self.assertEqual(restore("3054", "התוצאה 354."), "התוצאה 3054.")
        self.assertEqual(restore("4044", "יצא 444"), "יצא 4044")
        self.assertEqual(restore("4735", "ערך 4,70035."), "ערך 4735.")
        self.assertEqual(restore("2054", "2054 תקין"), "2054 תקין")
        self.assertEqual(restore("354", "שלוש מאות הן 354"), "שלוש מאות הן 354")
        self.assertEqual(restore("120 80", "לחץ 120 80"), "לחץ 120 80")

    def test_amputation_pharynx_phrase_becomes_full(self):
        convert = siteapp._apply_medical_term_glossary
        self.assertEqual(convert("קטיעה מלוע"), "מלאה")
        self.assertEqual(convert("קטיעה כמעט מלוע"), "מלאה")
        self.assertEqual(
            convert("נראית קטיעה מלוע של האצבע."),
            "נראית מלאה של האצבע.",
        )
        self.assertEqual(convert("אדמומיות במלוע."), "אדמומיות במלוע.")
        self.assertEqual(convert("קטיעה מלאה."), "קטיעה מלאה.")
        self.assertEqual(convert("אדמומיות בלאה."), "אדמומיות בלוע.")

    def test_where_is_the_pain_phrase(self):
        convert = siteapp._apply_medical_term_glossary
        self.assertEqual(convert("איפה הקב"), "איפה הכאב")
        self.assertEqual(convert("שואל איפה הקב עכשיו."), "שואל איפה הכאב עכשיו.")
        self.assertEqual(convert("איפה הקבלה"), "איפה הקבלה")

    def test_im_only_at_sentence_start(self):
        convert = siteapp._apply_medical_term_glossary
        self.assertEqual(convert("עם יש כאב."), "אם יש כאב.")
        self.assertEqual(convert("יש כאב. עם אין שיפור."), "יש כאב. אם אין שיפור.")
        self.assertEqual(convert("שורה\nעם הכאב נמשך"), "שורה\nאם הכאב נמשך")
        self.assertEqual(convert("בא עם המטופל."), "בא עם המטופל.")
        self.assertEqual(convert("הכאב עמוק."), "הכאב עמוק.")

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
