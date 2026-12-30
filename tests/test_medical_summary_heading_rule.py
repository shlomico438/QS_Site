# -*- coding: utf-8 -*-
"""Trained doctors follow the personal template; untrained doctors keep site headings."""
import unittest

import siteapp


class MedicalSummaryHeadingRuleTest(unittest.TestCase):
    def test_trained_doctor_site_rule_omits_extracted_heading_list(self):
        rule = siteapp._medical_summary_heading_rule(personal_task2=True, specialty="orthopedics")
        self.assertNotIn("The doctor's training letter uses these section headings", rule)
        self.assertNotIn("- בבדיקה", rule)
        self.assertNotIn("- המלצות", rule)
        self.assertIn("doctor's personal template", rule)
        self.assertIn("Use only the section headings written in the doctor's personal template", rule)
        self.assertIn("flowing sentences that use the full line width", rule)
        self.assertIn("write the anamnesis before that heading", rule)

    def test_untrained_default_keeps_site_heading_rule(self):
        rule = siteapp._medical_summary_heading_rule(personal_task2=False, specialty="")
        self.assertIn("Do NOT include any section title or label", rule)
        self.assertIn("'תלונה:'", rule)
        self.assertIn("'ממצאים:'", rule)
        self.assertIn("'המלצות למטופל:'", rule)
        self.assertNotIn("doctor's personal template", rule)

    def test_untrained_orthopedics_keeps_specialty_headings(self):
        rule = siteapp._medical_summary_heading_rule(personal_task2=False, specialty="orthopedics")
        self.assertIn("internal orthopedics subsection headings", rule)
        self.assertIn("בדיקה אורתופדית", rule)

    def test_untrained_neurology_keeps_specialty_headings(self):
        rule = siteapp._medical_summary_heading_rule(personal_task2=False, specialty="neurology")
        self.assertIn("internal neurology subsection headings", rule)
        self.assertIn("History of Present Illness", rule)
