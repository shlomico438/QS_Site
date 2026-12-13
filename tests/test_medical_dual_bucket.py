"""Medical dual-bucket storage: Israel audio/docs writes + EU read fallback."""
import os
import unittest
from unittest import mock


class MedicalDualBucketTests(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {
            'MEDICAL_S3_BUCKET': 'quickscribe-medical-documents-il',
            'MEDICAL_AUDIO_S3_BUCKET': 'quickscribe-medical-audio-il',
            'MEDICAL_S3_REGION': 'il-central-1',
            'MEDICAL_S3_LEGACY_REGION': 'eu-north-1',
            # Leave MEDICAL_S3_LEGACY_BUCKET unset → auto historic EU fallback
        }, clear=False)
        self._env.start()
        import siteapp
        self.siteapp = siteapp

    def tearDown(self):
        self._env.stop()

    def test_bucket_names_and_auto_legacy(self):
        self.assertEqual(self.siteapp._medical_docs_bucket_name(), 'quickscribe-medical-documents-il')
        self.assertEqual(self.siteapp._medical_audio_bucket_name(), 'quickscribe-medical-audio-il')
        self.assertEqual(self.siteapp._medical_legacy_bucket_name(), 'quickscribe-hippa-backet')

    def test_primary_bucket_by_key(self):
        self.assertEqual(
            self.siteapp._medical_primary_bucket_for_key('raw-audio/users/u1/a.webm'),
            'quickscribe-medical-audio-il',
        )
        self.assertEqual(
            self.siteapp._medical_primary_bucket_for_key('transcripts/users/u1/a.json'),
            'quickscribe-medical-documents-il',
        )
        self.assertEqual(
            self.siteapp._medical_primary_bucket_for_key('summaries/users/u1/a.json'),
            'quickscribe-medical-documents-il',
        )

    def test_read_buckets_order(self):
        self.assertEqual(
            self.siteapp._medical_read_buckets_for_key('raw-audio/users/u1/a.webm'),
            ['quickscribe-medical-audio-il', 'quickscribe-hippa-backet'],
        )
        self.assertEqual(
            self.siteapp._medical_read_buckets_for_key('transcripts/users/u1/a.json'),
            ['quickscribe-medical-documents-il', 'quickscribe-hippa-backet'],
        )

    def test_storage_profile_split(self):
        audio_prof = self.siteapp._resolve_storage_profile('u1', is_medical=True)
        self.assertTrue(audio_prof['is_medical'])
        self.assertEqual(audio_prof['bucket'], 'quickscribe-medical-audio-il')
        self.assertEqual(audio_prof['audio_bucket'], 'quickscribe-medical-audio-il')
        self.assertEqual(audio_prof['docs_bucket'], 'quickscribe-medical-documents-il')

        docs_prof = self.siteapp._resolve_storage_profile(
            'u1',
            input_s3_key='transcripts/users/u1/a.json',
            is_medical=True,
        )
        self.assertEqual(docs_prof['bucket'], 'quickscribe-medical-documents-il')

    def test_regions(self):
        self.assertEqual(
            self.siteapp._s3_region_for_bucket('quickscribe-medical-audio-il'),
            'il-central-1',
        )
        self.assertEqual(
            self.siteapp._s3_region_for_bucket('quickscribe-hippa-backet'),
            'eu-north-1',
        )

    def test_legacy_disable(self):
        with mock.patch.dict(os.environ, {'MEDICAL_S3_LEGACY_BUCKET': 'none'}):
            self.assertEqual(self.siteapp._medical_legacy_bucket_name(), '')
            self.assertEqual(
                self.siteapp._medical_read_buckets_for_key('raw-audio/users/u1/a.webm'),
                ['quickscribe-medical-audio-il'],
            )

    def test_single_bucket_mode_when_audio_unset(self):
        with mock.patch.dict(os.environ, {
            'MEDICAL_S3_BUCKET': 'quickscribe-hippa-backet',
            'MEDICAL_AUDIO_S3_BUCKET': '',
            'MEDICAL_S3_LEGACY_BUCKET': 'none',
        }, clear=False):
            self.assertEqual(
                self.siteapp._medical_audio_bucket_name(),
                'quickscribe-hippa-backet',
            )
            self.assertEqual(self.siteapp._medical_legacy_bucket_name(), '')
            prof = self.siteapp._resolve_storage_profile('u1', is_medical=True)
            self.assertEqual(prof['bucket'], 'quickscribe-hippa-backet')
            self.assertEqual(prof['docs_bucket'], 'quickscribe-hippa-backet')


if __name__ == '__main__':
    unittest.main()
