"""The public helper link always selects the highest setup version in R2."""

import unittest

import siteapp


class HelperSetupKeyTests(unittest.TestCase):
    def test_picks_highest_version(self):
        keys = [
            "download/QuickScribeMedicalHelper-Setup-0.1.0.exe",
            "download/QuickScribeMedicalHelper-Setup-0.2.0.exe",
            "download/QuickScribeMedicalHelper-Setup-0.1.9.exe",
            "download/notes.txt",
            "raw-audio/users/x/job.wav",
        ]
        self.assertEqual(
            siteapp._latest_helper_setup_key(keys),
            "download/QuickScribeMedicalHelper-Setup-0.2.0.exe",
        )

    def test_ignores_unversioned_and_partial_names(self):
        keys = [
            "download/QuickScribeMedicalHelper-Setup.exe",
            "download/QuickScribeMedicalHelper-Setup-1.0.exe",
            "download/QuickScribeMedicalHelper-Setup-0.1.0.zip",
        ]
        self.assertIsNone(siteapp._latest_helper_setup_key(keys))
