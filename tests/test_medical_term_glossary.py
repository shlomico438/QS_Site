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

    def test_fixes_inhalations_missing_lamed(self):
        text = "סימביקורט ניתן בעבר באינהציות."
        out = siteapp._apply_medical_term_glossary(text)
        self.assertEqual(out, "סימביקורט ניתן בעבר באינהלציות.")
        self.assertEqual(
            siteapp._apply_medical_term_glossary("ניתנה אינהציה בבוקר"),
            "ניתנה אינהלציה בבוקר",
        )
        self.assertEqual(
            siteapp._apply_medical_term_glossary("אינהלציות כבר תקינות"),
            "אינהלציות כבר תקינות",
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
        twice = siteapp._protect_ltr_latin_number_spans(out)
        self.assertEqual(twice, out)
        crossed = siteapp._protect_ltr_latin_number_spans(
            "עם היצרות במפרק DRUJ.\nEMG\nלא צוין."
        )
        druj_line, emg_line, rest = crossed.split("\n")
        self.assertIn("\u202ADRUJ\u202c.", druj_line)
        self.assertEqual(emg_line, "\u202aEMG\u202c")
        self.assertEqual(rest, "לא צוין.")

    def test_collapses_repeated_diagnosis_blocks(self):
        note = (
            "בבדיקה\n"
            "אצבע 4.\n\n"
            "DIAGNOSIS                    : VOLAR PLATE AVULSION FRACTURE,\n"
            "PIPJ, RIGHT RING DIGIT\n\n"
            "DIAGNOSIS. VOLAR PLATE AVULSION FRACTURE, PIPJ, RIGHT RING DIGIT\n\n"
            "**המלצות**\n"
            "מעקב."
        )
        out = siteapp._collapse_duplicate_diagnosis_blocks(note)
        plain = out.replace("\u202a", "").replace("\u202c", "")
        self.assertEqual(plain.count("DIAGNOSIS"), 1)
        self.assertIn("DIAGNOSIS: VOLAR PLATE AVULSION FRACTURE, PIPJ, RIGHT RING DIGIT", plain)
        self.assertIn("**המלצות**", plain)
        chief, exam, rec = siteapp._dedupe_diagnosis_blocks_across_fields(
            "בבדיקה\nDIAGNOSIS: VOLAR PLATE AVULSION FRACTURE, PIPJ, RIGHT RING DIGIT",
            "DIAGNOSIS. VOLAR PLATE AVULSION FRACTURE, PIPJ, RIGHT RING DIGIT",
            "**המלצות**\nמעקב.",
        )
        self.assertEqual(chief.replace("\u202a", "").replace("\u202c", "").count("DIAGNOSIS"), 1)
        self.assertNotIn("DIAGNOSIS", exam)
        self.assertIn("מעקב", rec)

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

    def test_fixes_hip_garden_to_pelvis(self):
        convert = siteapp._apply_medical_term_glossary
        self.assertEqual(convert("הגן הירך"), "אגן הירך")
        self.assertEqual(convert("כאב בהגן הירך מימין."), "כאב באגן הירך מימין.")
        self.assertEqual(convert("הגן הירכיים"), "אגן הירכיים")
        self.assertEqual(convert("צילום להגן הירכיים."), "צילום לאגן הירכיים.")
        self.assertEqual(convert("הגן הירכי"), "אגן הירכיים")
        self.assertEqual(convert("הגן הירכי."), "אגן הירכיים.")
        self.assertEqual(convert("כאב בהגן הירכי."), "כאב באגן הירכיים.")
        self.assertEqual(convert("הירך של הגן"), "אגן הירך")
        self.assertEqual(convert("הירך של הגן ה—"), "אגן הירך ה—")
        self.assertEqual(convert("הירכי של הגן"), "אגן הירכיים")
        self.assertEqual(convert("הגן הצוואר"), "אגן הצוואר")
        self.assertEqual(convert("שבר את הגן ה—"), "שבר את אגן ה—")
        self.assertEqual(convert("כאב בהגן הצוואר."), "כאב באגן הצוואר.")
        self.assertEqual(convert("ההגירכי"), "אגן הירכיים")
        self.assertEqual(convert("ן ההגירכי."), "ן אגן הירכיים.")
        self.assertEqual(convert("הילד שיחק בגן."), "הילד שיחק בגן.")
        self.assertEqual(convert("הגן סגור היום."), "הגן סגור היום.")
        self.assertEqual(convert("בגן הילדים."), "בגן הילדים.")
        self.assertEqual(convert("אגן הירך תקין."), "אגן הירך תקין.")
        self.assertEqual(convert("אגן הירכיים תקין."), "אגן הירכיים תקין.")
        from aws_transcribe_stream import _medical_live_glossary_payload
        live = _medical_live_glossary_payload({
            'type': 'partial',
            'text': 'שבר את הירך של הגן ה— הגן הירכי. ההגירכי.',
        })
        self.assertEqual(live['text'], 'שבר את אגן הירך ה— אגן הירכיים. אגן הירכיים.')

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

    def test_half_duration_stays_words(self):
        convert = siteapp._apply_medical_term_glossary
        self.assertEqual(convert("שבועיים וחצי"), "שבועיים וחצי")
        self.assertEqual(convert("שבוע וחצי"), "שבוע וחצי")
        self.assertEqual(convert("יומיים וחצי"), "יומיים וחצי")
        self.assertEqual(convert("חצי שעה"), "חצי שעה")
        self.assertEqual(convert("שני שבועות וחצי"), "2 שבועות וחצי")
        self.assertEqual(convert("שלושה וחצי"), "3.5")
        self.assertEqual(convert("כשנה וחצי"), "כשנה וחצי")
        self.assertEqual(convert("לפני כשנה וחצי"), "לפני כשנה וחצי")
        self.assertEqual(convert("כשבועיים וחצי"), "כשבועיים וחצי")
        self.assertEqual(convert("כחודש וחצי"), "כחודש וחצי")
        self.assertEqual(convert("לשנה וחצי"), "לשנה וחצי")
        self.assertEqual(convert("חצי כשנה"), "חצי כשנה")
        self.assertEqual(convert("שנים וחצי"), "שנים וחצי")
        self.assertEqual(convert("שלוש שנים וחצי"), "3 שנים וחצי")
        self.assertEqual(convert("כדור וחצי"), "כדור וחצי")
        self.assertEqual(convert("חצי כדור"), "0.5 כדור")
        self.assertEqual(convert("שניים וחצי"), "2.5")

    def test_oblique_view_is_english(self):
        convert = siteapp._apply_medical_term_glossary
        plain = lambda text: convert(text).replace("\u202a", "").replace("\u202c", "")
        self.assertEqual(
            plain("הפניה לצילום כף יד שמאל בזווית אובליק"),
            "הפניה לצילום כף יד שמאל בזווית OBLIQUE",
        )
        self.assertEqual(plain("צילום אובליק"), "צילום OBLIQUE")
        self.assertEqual(plain("באובליק"), "ב-OBLIQUE")
        self.assertEqual(plain("oblique view"), "OBLIQUE view")

    def test_summary_layout_joint_and_followup_spacing(self):
        convert = lambda text: siteapp._apply_medical_term_glossary(text, summary_layout=True)
        plain = lambda text: convert(text).replace("\u202a", "").replace("\u202c", "").replace("\u200f", "")
        joint = plain("המפרק יציב בבדיקת MCPJ 5")
        self.assertEqual(joint, "המפרק יציב בבדיקת\nMCPJ 5")
        self.assertEqual(plain("DIPJ – אצבע 5"), "DIPJ – אצבע 5")
        spaced = plain("לקבוע תור בעוד  שלושה שבועות")
        self.assertEqual(spaced, "לקבוע תור בעוד 3 שבועות")
        broken = plain("לקבוע תור בעוד\nשלושה שבועות")
        self.assertEqual(broken, "לקבוע תור בעוד 3 שבועות")
        self.assertEqual(plain("בגיל    19"), "בגיל 19")
        self.assertEqual(plain("16/12/       2026"), "16/12/2026")
        self.assertEqual(
            plain("הפניה ל    MRI\n\nהעצמות ו    MRI"),
            "הפניה ל MRI\nהעצמות ו MRI",
        )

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
