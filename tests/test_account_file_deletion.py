import os
import unittest
from unittest import mock


class _FakeS3:
    def __init__(self, versions=None, fail_delete=False):
        self.versions = list(versions or [])
        self.fail_delete = fail_delete
        self.deleted = []
        self.list_calls = []

    def list_object_versions(self, **kwargs):
        self.list_calls.append(kwargs)
        prefix = kwargs.get('Prefix') or ''
        matched = [item for item in self.versions if str(item.get('Key') or '').startswith(prefix)]
        return {
            'Versions': [item for item in matched if not item.get('DeleteMarker')],
            'DeleteMarkers': [
                {'Key': item['Key'], 'VersionId': item['VersionId']}
                for item in matched if item.get('DeleteMarker')
            ],
            'IsTruncated': False,
        }

    def delete_objects(self, Bucket, Delete):
        if self.fail_delete:
            return {'Errors': [{'Key': 'x', 'Code': 'AccessDenied'}], 'Deleted': []}
        objects = list((Delete or {}).get('Objects') or [])
        self.deleted.extend(objects)
        gone = {(item.get('Key'), item.get('VersionId')) for item in objects}
        self.versions = [
            item for item in self.versions
            if (item.get('Key'), item.get('VersionId')) not in gone
        ]
        return {'Deleted': objects, 'Errors': []}


class AccountFileDeletionTests(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {
            'S3_BUCKET': 'standard-bucket',
            'MEDICAL_S3_BUCKET': 'docs-bucket',
            'MEDICAL_AUDIO_S3_BUCKET': 'audio-bucket',
            'MEDICAL_S3_LEGACY_BUCKET': 'legacy-bucket',
        }, clear=False)
        self._env.start()
        import siteapp
        self.siteapp = siteapp

    def tearDown(self):
        self._env.stop()

    def test_deletes_every_version_and_delete_marker_for_the_account(self):
        docs = _FakeS3([
            {'Key': 'summaries/users/doc-1/visit.json', 'VersionId': 'v1'},
            {'Key': 'summaries/users/doc-1/visit.json', 'VersionId': 'v2'},
            {'Key': 'transcripts/users/doc-1/visit.json', 'VersionId': 't1', 'DeleteMarker': True},
            {'Key': 'summaries/users/other/visit.json', 'VersionId': 'keep'},
        ])
        audio = _FakeS3([
            {'Key': 'raw-audio/users/doc-1/visit.webm', 'VersionId': 'a1'},
            {'Key': 'raw-audio/users/doc-1/visit.webm', 'VersionId': 'a0'},
        ])
        standard = _FakeS3([
            {'Key': 'users/doc-1/output/visit.json', 'VersionId': 's1'},
            {'Key': 'users/doc-1/medical/default-signature', 'VersionId': 'sig'},
            {'Key': 'users/other/output/visit.json', 'VersionId': 'keep'},
        ])
        legacy = _FakeS3([
            {'Key': 'users/doc-1/summaries/old.json', 'VersionId': 'old'},
        ])
        clients = {
            'standard-bucket': standard,
            'docs-bucket': docs,
            'audio-bucket': audio,
            'legacy-bucket': legacy,
        }

        deleted = self.siteapp._delete_account_storage(
            'doc-1',
            client_factory=lambda bucket: clients[bucket],
        )

        self.assertEqual(deleted, 8)
        self.assertEqual(docs.versions, [{'Key': 'summaries/users/other/visit.json', 'VersionId': 'keep'}])
        self.assertEqual(audio.versions, [])
        self.assertEqual(standard.versions, [{'Key': 'users/other/output/visit.json', 'VersionId': 'keep'}])
        self.assertEqual(legacy.versions, [])
        deleted_ids = {(item['Key'], item.get('VersionId')) for item in docs.deleted}
        self.assertIn(('transcripts/users/doc-1/visit.json', 't1'), deleted_ids)

    def test_failed_version_delete_raises(self):
        client = _FakeS3(
            [{'Key': 'summaries/users/doc-1/visit.json', 'VersionId': 'v1'}],
            fail_delete=True,
        )
        with self.assertRaises(RuntimeError):
            self.siteapp._delete_account_storage(
                'doc-1',
                client_factory=lambda bucket: client,
            )

    def test_rejects_unsafe_user_id(self):
        with self.assertRaises(ValueError):
            self.siteapp._delete_account_storage('../other')
