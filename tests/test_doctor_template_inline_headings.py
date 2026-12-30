# -*- coding: utf-8 -*-
"""Inline ``ברקע:`` mid-paragraph must land under the ברקע heading."""
import unittest

import siteapp


class DoctorTemplateInlineHeadingsTest(unittest.TestCase):
    def test_lift_inline_background_marker(self):
        headings = ["הנדון", "ברקע", "רגישות", "תרופות", "בבדיקה", "לסיכום", "המלצות"]
        chief = (
            "בן 51 מגיע להתייעצות. לא צוין כאב לאחר ארוחות. "
            "ברקע: יתר לחץ דם, טרומבוציטופניה, ניתוחים בעבר."
        )
        exam = "**בבדיקה:**\nבטן רכה, לא רגישה."
        rec = "לסיכום: CHOLELITHIASIS.\n- הפניה לניתוח."
        letter, exam_out, rec_out = siteapp._enforce_doctor_template_headings(
            chief, exam, rec, headings
        )
        self.assertEqual(exam_out, "")
        self.assertEqual(rec_out, "")
        self.assertIn("הנדון\nבן 51 מגיע להתייעצות.", letter)
        self.assertIn("ברקע\nיתר לחץ דם, טרומבוציטופניה, ניתוחים בעבר.", letter)
        # Background must not remain glued under הנדון.
        handon = letter.split("ברקע", 1)[0]
        self.assertNotIn("יתר לחץ דם", handon)
        self.assertIn("בבדיקה\nבטן רכה, לא רגישה.", letter)
        self.assertIn("לסיכום\nCHOLELITHIASIS.", letter)

    def test_does_not_lift_summary_or_meds_markers(self):
        """Peeling לסיכום/תרופות mid-letter put exam under תרופות — must not happen."""
        headings = ["הנדון", "ברקע", "רגישות", "תרופות", "בבדיקה", "לסיכום", "המלצות"]
        chief = (
            "עדן בן חיים\n"
            "כאבים במפסעות.\n"
            "רגישות\nלא ידוע\n"
            "תרופות\nאין\n"
            "בבדיקה\nדיבור תקין.\nטונוס לא צוין.\n"
            "לסיכום\nרושם מוסקולוסקלטלי.\n"
            "המלצות\n· מעקב"
        )
        lifted = siteapp._lift_inline_section_markers(chief, headings)
        # No rewrite when markers are already proper heading lines.
        self.assertEqual(lifted, chief)
        letter, _, _ = siteapp._enforce_doctor_template_headings(chief, "", "", headings)
        meds = letter.split("תרופות", 1)[1].split("בבדיקה", 1)[0]
        exam = letter.split("בבדיקה", 1)[1].split("לסיכום", 1)[0]
        self.assertIn("אין", meds)
        self.assertNotIn("דיבור תקין", meds)
        self.assertIn("דיבור תקין", exam)

    def test_trailing_summary_colon_not_lifted_from_chief(self):
        headings = ["הנדון", "ברקע", "בבדיקה", "לסיכום", "המלצות"]
        chief = "בת 34 עם כאבים. לסיכום: חשד לבקע."
        exam = "בבדיקה\nבטן רכה."
        lifted = siteapp._lift_inline_section_markers(chief + "\n" + exam, headings)
        # Must keep לסיכום: glued — lifting it early dumps exam into the wrong bucket.
        self.assertIn("לסיכום: חשד לבקע.", lifted)
        self.assertNotIn("\nלסיכום\nחשד לבקע.", lifted)

    def test_exam_findings_leaked_under_meds_are_moved(self):
        headings = ["הנדון", "ברקע", "רגישות", "תרופות", "בבדיקה", "לסיכום", "המלצות"]
        chief = (
            "הנדון\nעדן בן חיים\n"
            "ברקע\n· לא צוין\n"
            "רגישות\nלא ידוע\n"
            "תרופות\nלא לוקחת תרופות כרגע\n"
            "דיבור תקין.\n"
            "טונוס לא צוין, ריגידיות לא נבדקה.\n"
            "CN – לא נבדק, שדות ראייה – לא נבדקו.\n"
            "לסיכום\nרושם מוסקולוסקלטלי.\n"
            "המלצות\n· מעקב"
        )
        letter, _, _ = siteapp._enforce_doctor_template_headings(chief, "", "", headings)
        meds = letter.split("תרופות", 1)[1].split("בבדיקה", 1)[0]
        exam = letter.split("בבדיקה", 1)[1].split("לסיכום", 1)[0]
        self.assertIn("לא לוקחת תרופות כרגע", meds)
        self.assertNotIn("דיבור תקין", meds)
        self.assertNotIn("טונוס", meds)
        self.assertIn("דיבור תקין", exam)
        self.assertIn("טונוס", exam)

    def test_exam_continues_on_same_line_without_colon(self):
        """``בבדיקה נמצאה…`` must open בבדיקה, not stay under הנדון."""
        headings = ["הנדון", "ברקע", "בבדיקה", "המלצות"]
        chief = (
            "הנדון\n"
            "המטופל, ילד בן 5 שנים, הגיע לאחר שנדפקה דלת על אצבע יד שמאל.\n"
            "בבדיקה נמצאה אצבע יד שמאל עם חתך שעובר דרך הצד הדיסטלי.\n"
            "אין סימני זיהום.\n"
            "הומלץ להמשך מעקב והחלפת חבישה בקופת חולים.\n"
            "יש להגיע לביקורת בעוד שבוע.\n"
            "הטקסט חייב להיבדק מול ההקלטה והרופא האחראי."
        )
        letter, _, _ = siteapp._enforce_doctor_template_headings(chief, "", "", headings)
        handon = letter.split("בבדיקה", 1)[0]
        exam = letter.split("בבדיקה", 1)[1].split("המלצות", 1)[0]
        rec = letter.split("המלצות", 1)[1]
        self.assertIn("ילד בן 5", handon)
        self.assertNotIn("נמצאה אצבע", handon)
        self.assertNotIn("הומלץ", handon)
        self.assertIn("נמצאה אצבע", exam)
        self.assertIn("אין סימני זיהום", exam)
        self.assertNotIn("הומלץ", exam)
        self.assertIn("הומלץ להמשך מעקב", rec)
        self.assertIn("יש להגיע לביקורת", rec)
        self.assertIn("הטקסט חייב להיבדק", rec)

    def test_page_chrome_selection_is_not_a_template(self):
        letter = (
            "**תלונה**\n"
            "כאב.\n"
            "\n"
            "**ממצאים**\n"
            "בדיקה.\n"
            "\n"
            "**סיכום ודיון**\n"
            "מעקב.\n"
            "\n"
            "**המלצות למטופל**\n"
            "מנוחה.\n"
            "\n"
            "חתימה קבועה\n"
            "תמונת חתימה\n"
            "בינתיים, הנה מה שמחכה לכם\n"
            "**כלים חזקים — מוכנים ברגע שהתמלול יסתיים**\n"
            "Aa\n"
            "העלאה\n"
            "ייצוא והורדה\n"
            "📝 תמלול מלא\n"
            "**פורמט:**\n"
            "📄 סיכום\n"
            "🎬 סרטון עם כתוביות\n"
            "קובץ וידאו עם התמלול חרוט על הווידאו (זמין רק כשהועלה קובץ וידאו)\n"
            "🎞️ כתוביות\n"
            "**פורמט:**\n"
            "**סיכום**\n"
            "הפורמט של המכתב נשאר כפי שהוא.\n"
        )
        headings = siteapp._extract_doctor_template_headings(letter)
        self.assertEqual(headings, ["תלונה", "ממצאים", "סיכום ודיון", "המלצות למטופל", "סיכום"])
        stripped = siteapp._strip_training_page_chrome(letter)
        self.assertNotIn("כלים חזקים", stripped)
        self.assertNotIn("ייצוא והורדה", stripped)
        self.assertNotIn("תמונת חתימה", stripped)
        self.assertNotIn("**פורמט:**", stripped)
        self.assertNotIn("📄 סיכום", stripped)
        self.assertNotIn("קובץ וידאו עם התמלול", stripped)
        self.assertIn("**סיכום**", stripped)
        self.assertIn("**תלונה**", stripped)
        self.assertIn("הפורמט של המכתב נשאר כפי שהוא.", stripped)
        self.assertIn("חתימה קבועה", stripped)

    def test_admin_header_lines_are_not_template_headings(self):
        letter = (
            "**שם: יוסי כהן**\n"
            "**ת.ז.: 123456789**\n"
            "**יעוץ טלפוני:**\n"
            "\n"
            "** **\n"
            "\n"
            "**תלונה**\n"
            "מתלונן על כאב.\n"
            "\n"
            "**ממצאים**\n"
            "קיימת בלט.\n"
            "\n"
            "**המלצות למטופל**\n"
            "מעקב בעוד שבוע.\n"
        )
        headings = siteapp._extract_doctor_template_headings(letter)
        self.assertEqual(headings, ["תלונה", "ממצאים", "המלצות למטופל"])
        labels = siteapp._extract_personal_section_labels(letter)
        self.assertEqual(labels.get("chief"), "תלונה")
        self.assertEqual(labels.get("exam"), "ממצאים")
        self.assertEqual(labels.get("rec"), "המלצות למטופל")

    def test_three_pane_telephone_template_keeps_separate_fields(self):
        headings = ["תלונה", "ממצאים", "המלצות למטופל"]
        chief = (
            "**שם: יוסי כהן**\n"
            "**ת.ז.: 123456789**\n"
            "**יעוץ טלפוני:**\n"
            "\n"
            "**תלונה**\n"
            "מתלונן על כאב בגב תחתון."
        )
        exam = "**ממצאים**\nקיימת בלט דיסק L4-L5."
        rec = "**המלצות למטופל**\nלהימנע מהרמה.\nיש להגיע לבדיקה בעוד שבועיים."
        chief_out, exam_out, rec_out = siteapp._enforce_doctor_template_headings(
            chief, exam, rec, headings
        )
        self.assertIn("שם: יוסי כהן", chief_out.replace("*", ""))
        self.assertIn("תלונה", chief_out)
        self.assertIn("מתלונן על כאב", chief_out)
        self.assertNotIn("ממצאים", chief_out)
        self.assertIn("ממצאים", exam_out)
        self.assertIn("בלט דיסק", exam_out)
        self.assertIn("המלצות למטופל", rec_out)
        self.assertIn("להימנע מהרמה", rec_out)
        self.assertTrue(exam_out.strip())
        self.assertTrue(rec_out.strip())

    def test_prior_visit_date_is_kept_without_background_heading(self):
        """Exam/recs-only templates must not drop dictated follow-up dates (22/06)."""
        headings = ["בבדיקה", "המלצות"]
        chief = (
            "ברקע\n"
            "בהמשך לביקור קודם מ-22/06/2025\n"
            "אבחנה קודמת: פציעה בכתף שמאל.\n"
            "בבדיקה\n"
            "כתף שמאל רגישה.\n"
            "המלצות\n"
            "מעקב בעוד 3 שבועות."
        )
        letter, _, _ = siteapp._enforce_doctor_template_headings(chief, "", "", headings)
        self.assertIn("22/06/2025", letter)
        self.assertIn("פציעה בכתף שמאל", letter)
        self.assertIn("כתף שמאל רגישה", letter)
        self.assertNotIn("\nברקע\n", "\n" + letter.replace("*", "") + "\n")
        self.assertLess(letter.find("22/06/2025"), letter.find("בבדיקה"))
        self.assertLess(letter.find("פציעה בכתף שמאל"), letter.find("בבדיקה"))
        self.assertLess(letter.find("בבדיקה"), letter.find("כתף שמאל רגישה"))

    def test_vitals_and_strength_slashes_are_kept(self):
        headings = ["בבדיקה", "המלצות"]
        chief = "בבדיקה\nלחץ דם 120/80\nכוח 5/5\nהמלצות\nמעקב."
        letter, _, _ = siteapp._enforce_doctor_template_headings(chief, "", "", headings)
        self.assertIn("120/80", letter)
        self.assertIn("5/5", letter)
        self.assertLess(letter.find("בבדיקה"), letter.find("120/80"))

    def test_anamnesis_stays_before_exam_heading(self):
        headings = ["בבדיקה", "המלצות"]
        chief = (
            "בן 40 בריא בדרך כלל.\n"
            "כאב בשורש כף היד לאחר חבלה.\n"
            "נפיחות קלה.\n"
            "בבדיקה\n"
            "הסתכלות תקינה.\n"
            "רגישות מקומית.\n"
            "המלצות\n"
            "מנוחה."
        )
        letter, _, _ = siteapp._enforce_doctor_template_headings(chief, "", "", headings)
        self.assertLess(letter.find("בן 40"), letter.find("בבדיקה"))
        self.assertLess(letter.find("כאב בשורש"), letter.find("בבדיקה"))
        self.assertLess(letter.find("נפיחות קלה"), letter.find("בבדיקה"))
        self.assertLess(letter.find("בבדיקה"), letter.find("הסתכלות"))
        self.assertNotRegex(letter.split("בבדיקה", 1)[0], r"(?m)^בבדיקה$")
        history = letter.split("בבדיקה", 1)[0]
        self.assertNotIn("\n", history.strip())

    def test_short_history_lines_reflow_into_one_paragraph(self):
        headings = ["בבדיקה", "המלצות"]
        chief = (
            "בן 40 בריא בדרך כלל.\n"
            "כאב לאחר חבלה.\n"
            "בבדיקה\n"
            "הסתכלות תקינה.\n"
            "רגישות מקומית.\n"
            "DIAGNOSIS: WRIST SPRAIN\n"
            "המלצות\n"
            "מנוחה.\n"
            "ביקורת."
        )
        letter, _, _ = siteapp._enforce_doctor_template_headings(chief, "", "", headings)
        self.assertIn("בן 40 בריא בדרך כלל. כאב לאחר חבלה.", letter)
        self.assertIn("הסתכלות תקינה. רגישות מקומית.", letter)
        self.assertIn("DIAGNOSIS: WRIST SPRAIN", letter)
        self.assertIn("מנוחה. ביקורת.", letter)

    def test_combined_slash_heading_still_dropped(self):
        headings = ["בבדיקה", "המלצות"]
        chief = "רגישות/תרופות\nבבדיקה\nבטן רכה.\nהמלצות\nמעקב."
        letter, _, _ = siteapp._enforce_doctor_template_headings(chief, "", "", headings)
        self.assertNotIn("רגישות/תרופות", letter)
        self.assertIn("בטן רכה", letter)

    def test_personal_rules_keep_dictated_prior_visit_history(self):
        rules = siteapp._PERSONAL_TEMPLATE_RUNTIME_RULES
        self.assertIn("בהמשך לביקור קודם", rules)
        self.assertIn("previous injuries", rules)
        self.assertIn("TRAINING EXAMPLES", rules)
        prompt = siteapp._default_medical_task2_prompt_summary_only()
        self.assertIn("בהמשך לביקור קודם", prompt)


if __name__ == "__main__":
    unittest.main()
