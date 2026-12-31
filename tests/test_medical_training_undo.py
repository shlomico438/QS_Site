# -*- coding: utf-8 -*-
"""Undo last doctor-training practice from saved examples."""
import unittest

import siteapp


def _example(eid, prompt, letter="letter", undone=False):
    preview = {"undone": True} if undone else {}
    return {
        "id": eid,
        "candidate_prompt": prompt,
        "doctor_summary": letter,
        "candidate_preview": preview,
        "accepted": not undone,
    }


class MedicalTrainingUndoPlanTest(unittest.TestCase):
    def test_disabled_profile_cannot_undo(self):
        plan = siteapp._doctor_prompt_undo_plan(
            {"status": "disabled", "active_prompt": "prompt-b"},
            [_example("2", "prompt-b"), _example("1", "prompt-a")],
        )
        self.assertFalse(plan["can_undo"])
        self.assertEqual(plan["reason"], "no_active_training")

    def test_no_live_practice_cannot_undo(self):
        plan = siteapp._doctor_prompt_undo_plan(
            {"status": "active", "active_prompt": "prompt-b"},
            [_example("1", "prompt-a", undone=True)],
        )
        self.assertFalse(plan["can_undo"])
        self.assertEqual(plan["reason"], "no_practice")

    def test_second_practice_restores_previous_prompt(self):
        plan = siteapp._doctor_prompt_undo_plan(
            {"status": "active", "active_prompt": "prompt-b"},
            [
                _example("2", "prompt-b", "later letter"),
                _example("1", "prompt-a", "first letter"),
            ],
        )
        self.assertTrue(plan["can_undo"])
        self.assertFalse(plan["restore_disabled"])
        self.assertEqual(plan["undo_example_id"], "2")
        self.assertEqual(plan["restore_example_id"], "1")
        self.assertEqual(plan["restore_prompt"], "prompt-a")
        self.assertEqual(plan["restore_letter"], "first letter")
        self.assertEqual(plan["remaining_count"], 1)

    def test_first_practice_restores_profession_template(self):
        plan = siteapp._doctor_prompt_undo_plan(
            {"status": "active", "active_prompt": "prompt-a"},
            [_example("1", "prompt-a", "first letter")],
        )
        self.assertTrue(plan["can_undo"])
        self.assertTrue(plan["restore_disabled"])
        self.assertEqual(plan["undo_example_id"], "1")
        self.assertEqual(plan["restore_prompt"], "")
        self.assertEqual(plan["remaining_count"], 0)

    def test_repeated_undo_skips_already_undone_practice(self):
        plan = siteapp._doctor_prompt_undo_plan(
            {"status": "active", "active_prompt": "prompt-b"},
            [
                _example("3", "prompt-c", undone=True),
                _example("2", "prompt-b", "second letter"),
                _example("1", "prompt-a", "first letter"),
            ],
        )
        self.assertTrue(plan["can_undo"])
        self.assertEqual(plan["undo_example_id"], "2")
        self.assertEqual(plan["restore_prompt"], "prompt-a")

    def test_public_plan_omits_prompt_and_letter(self):
        plan = siteapp._doctor_prompt_undo_plan(
            {"status": "active", "active_prompt": "prompt-b"},
            [_example("2", "prompt-b"), _example("1", "prompt-a", "first letter")],
        )
        public = siteapp._doctor_prompt_public_undo_plan(plan)
        self.assertEqual(
            set(public.keys()),
            {"can_undo", "restore_disabled", "remaining_count", "reason"},
        )
        self.assertNotIn("restore_prompt", public)
        self.assertNotIn("restore_letter", public)


if __name__ == "__main__":
    unittest.main()
