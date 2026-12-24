import unittest
from unittest.mock import patch


class HematologySpecialtyTests(unittest.TestCase):
    def test_specialty_aliases_normalize_to_hematology(self):
        from medical_saas import MEDICAL_PROFESSIONAL_SPECIALTIES, normalize_professional_specialty

        self.assertIn("hematology", MEDICAL_PROFESSIONAL_SPECIALTIES)
        self.assertEqual(normalize_professional_specialty("hematology"), "hematology")
        self.assertEqual(normalize_professional_specialty("Hematologist"), "hematology")
        self.assertEqual(normalize_professional_specialty("haematology"), "hematology")
        self.assertEqual(normalize_professional_specialty("המטולוגיה"), "hematology")
        self.assertEqual(normalize_professional_specialty("not-a-profession"), "")

    def test_hematology_uses_general_template_and_labels(self):
        import siteapp

        self.assertEqual(siteapp._specialty_template_key("hematology"), "")
        labels = siteapp._medical_summary_section_labels("hematology")
        default_labels = siteapp._medical_summary_section_labels("physician")
        self.assertEqual(labels, default_labels)
        self.assertEqual(labels["chief"], "תלונה")
        self.assertEqual(labels["exam"], "ממצאים")
        self.assertNotEqual(labels["chief"], "תכנים מרכזיים")
        self.assertNotIn("אורתופד", labels["exam"])

        with patch.object(siteapp, "_medical_professional_specialty", return_value="hematology"), \
             patch.object(siteapp, "_doctor_prompt_profile_active_prompt", return_value=""), \
             patch.object(siteapp, "_render_medical_task2_prompt_override", return_value=""):
            prompt, source = siteapp._resolve_medical_task2_prompt_with_source(
                "Hebrew", "he", user_id="user-hematology"
            )
        self.assertEqual(source, "default")
        self.assertIn("chief_complaint", prompt)
        self.assertNotIn("תכנים מרכזיים", prompt)
        self.assertNotIn("בדיקה אורתופדית", prompt)

    def test_profession_change_to_hematology_resets_training(self):
        from medical_saas import specialty_change_resets_training

        self.assertTrue(specialty_change_resets_training("physician", "hematology"))
        self.assertTrue(specialty_change_resets_training("orthopedics", "המטולוגיה"))
        self.assertFalse(specialty_change_resets_training("hematology", "hematologist"))


if __name__ == "__main__":
    unittest.main()
