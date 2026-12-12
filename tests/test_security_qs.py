"""Auth gates added for the QS-02 through QS-09 findings."""
import os
import unittest
from unittest.mock import patch

import siteapp


class SecurityQsTests(unittest.TestCase):
    def setUp(self):
        self.client = siteapp.app.test_client()
        self._sim = siteapp.SIMULATION_MODE

    def tearDown(self):
        siteapp.SIMULATION_MODE = self._sim
        os.environ.pop('GPU_CALLBACK_SECRET', None)
        siteapp.job_results_cache.pop('job-owned', None)
        siteapp.pending_job_info.pop('job-owned', None)

    def test_presign_rejects_unscoped_and_unowned_keys(self):
        open_key = self.client.post('/api/get_presigned_url', json={'s3Key': 'other/file.mp4'})
        self.assertEqual(open_key.status_code, 403)
        owned = self.client.post(
            '/api/get_presigned_url',
            json={'s3Key': 'users/11111111-1111-1111-1111-111111111111/output/a.json', 'userId': 'someone-else'},
        )
        self.assertEqual(owned.status_code, 401)
        medical_guest = self.client.post(
            '/api/get_presigned_url',
            json={'s3Key': 'raw-audio/users/anonymous/rec.webm', 'userId': 'anonymous'},
        )
        self.assertEqual(medical_guest.status_code, 403)
        _owner, err = siteapp._authorize_s3_read('users/anonymous/input/clip.mp4')
        self.assertIsNone(err)

    def test_delete_and_training_require_session(self):
        deleted = self.client.post('/api/delete_job', json={'jobId': 'abc', 'userId': 'victim'})
        self.assertEqual(deleted.status_code, 401)
        profile = self.client.post('/api/medical_training/profile', json={'userId': 'victim'})
        self.assertEqual(profile.status_code, 401)
        scale = self.client.post('/api/runpod_scale', json={'min': 0})
        self.assertEqual(scale.status_code, 401)

    def test_owned_job_status_requires_the_owner(self):
        siteapp.job_results_cache['job-owned'] = {
            'jobId': 'job-owned',
            'status': 'completed',
            'input_s3_key': 'users/owner-1/output/t.json',
            'segments': [{'text': 'private'}],
        }
        blocked = self.client.get('/api/check_status/job-owned')
        self.assertEqual(blocked.status_code, 401)
        with patch.object(siteapp, '_supabase_user_id_from_request', return_value='owner-1'):
            allowed = self.client.get('/api/check_status/job-owned')
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.get_json().get('segments'), [{'text': 'private'}])

    def test_worker_callback_and_debug_routes_fail_closed(self):
        siteapp.SIMULATION_MODE = False
        self.assertEqual(self.client.post('/api/gpu_callback', json={'jobId': 'x'}).status_code, 401)
        self.assertEqual(self.client.post('/api/gpu_started', json={'jobId': 'x'}).status_code, 401)
        self.assertEqual(self.client.get('/api/debug_job/x').status_code, 404)
        self.assertEqual(self.client.post('/api/start_process').status_code, 404)
        os.environ['GPU_CALLBACK_SECRET'] = 'test-callback-secret'
        wrong = self.client.post('/api/gpu_callback?token=nope', json={'jobId': 'x'})
        self.assertEqual(wrong.status_code, 401)
        ok = self.client.post('/api/gpu_callback?token=test-callback-secret', json={})
        self.assertEqual(ok.status_code, 400)
        urls = siteapp._worker_callback_urls('https://www.getquickscribe.com', 'job-1')
        self.assertIn('token=test-callback-secret', urls['callback_url'])
        self.assertTrue(urls['callback_url'].startswith('https://www.getquickscribe.com/api/gpu_callback?'))

    def test_scale_to_zero_is_rejected_for_a_signed_in_user(self):
        with patch.object(siteapp, '_supabase_user_id_from_request', return_value='owner-1'):
            res = self.client.post('/api/runpod_scale', json={'min': 0})
        self.assertEqual(res.status_code, 400)

    def test_rate_limit_trips(self):
        bucket = 'unit-rate'
        self.assertTrue(siteapp._sliding_rate_allow(bucket, 'ip', 2, 60))
        self.assertTrue(siteapp._sliding_rate_allow(bucket, 'ip', 2, 60))
        self.assertFalse(siteapp._sliding_rate_allow(bucket, 'ip', 2, 60))

    def test_upload_and_storage_routes_do_not_trust_body_user_id(self):
        victim = '11111111-1111-1111-1111-111111111111'
        attacker = '22222222-2222-2222-2222-222222222222'
        victim_key = f'users/{victim}/input/a.mp4'
        routes = [
            ('/api/sign-s3', {'filename': 'a.mp4'}),
            ('/api/sign-s3-multipart-init', {'filename': 'a.mp4', 'fileSize': 10}),
            ('/api/sign-s3-multipart-part-urls', {'s3Key': victim_key, 'uploadId': 'u', 'partNumbers': [1]}),
            ('/api/sign-s3-multipart-complete', {'s3Key': victim_key, 'uploadId': 'u', 'parts': [{'partNumber': 1, 'eTag': 'x'}]}),
            ('/api/sign-s3-multipart-abort', {'s3Key': victim_key, 'uploadId': 'u'}),
            ('/api/delete-uploaded-input', {'s3Key': victim_key}),
        ]
        for path, body in routes:
            payload = {**body, 'userId': victim}
            self.assertEqual(self.client.post(path, json=payload).status_code, 401, path)
            with patch.object(siteapp, '_supabase_user_id_from_request', return_value=attacker):
                self.assertEqual(self.client.post(path, json=payload).status_code, 403, path)
        # A medical delete without a session is refused by the entitlement check.
        med = self.client.post(
            '/api/delete-uploaded-input',
            json={'s3Key': f'raw-audio/users/{victim}/x.webm', 'userId': victim, 'isMedical': True},
        )
        self.assertIn(med.status_code, (401, 403))

    def test_save_job_result_requires_the_key_owner(self):
        victim = '11111111-1111-1111-1111-111111111111'
        attacker = '22222222-2222-2222-2222-222222222222'
        victim_key = f'users/{victim}/input/a.mp4'
        body = {'userId': victim, 'input_s3_key': victim_key, 'segments': [{'text': 'forged'}]}
        with patch.object(siteapp, '_put_transcript_json_to_s3', return_value='out.json') as put:
            self.assertEqual(self.client.post('/api/save_job_result', json=body).status_code, 401)
            with patch.object(siteapp, '_supabase_user_id_from_request', return_value=attacker):
                self.assertEqual(self.client.post('/api/save_job_result', json=body).status_code, 403)
                forged_guest = {**body, 'userId': 'anonymous'}
                self.assertEqual(self.client.post('/api/save_job_result', json=forged_guest).status_code, 403)
            put.assert_not_called()
            with patch.object(siteapp, '_supabase_user_id_from_request', return_value=victim):
                ok = self.client.post('/api/save_job_result', json=body)
            self.assertEqual(ok.status_code, 200)
            guest = self.client.post('/api/save_job_result', json={
                'userId': 'anonymous',
                'input_s3_key': 'users/anonymous/input/g.mp4',
                'segments': [{'text': 'guest'}],
            })
            self.assertEqual(guest.status_code, 200)
            medical_forged = self.client.post('/api/save_job_result', json={
                'userId': victim,
                'input_s3_key': f'raw-audio/users/{victim}/x.webm',
                'isMedical': True,
                'segments': [{'text': 'forged'}],
            })
            self.assertIn(medical_forged.status_code, (401, 403))

    def test_charge_job_credits_uses_the_signed_in_user_only(self):
        victim = '11111111-1111-1111-1111-111111111111'
        attacker = '22222222-2222-2222-2222-222222222222'
        body = {'userId': victim, 'jobId': 'job-x', 'input_s3_key': f'users/{victim}/input/a.mp4'}
        self.assertEqual(self.client.post('/api/charge_job_credits', json=body).status_code, 401)
        with patch.object(siteapp, '_supabase_user_id_from_request', return_value=attacker):
            self.assertEqual(self.client.post('/api/charge_job_credits', json=body).status_code, 403)

    def test_socket_join_refuses_server_owned_rooms(self):
        joinable = siteapp._socket_room_joinable
        self.assertFalse(joinable('qs_medical_live:11111111-2222-3333-4444-555555555555'))
        self.assertFalse(joinable('QS_medical_live:abc'))
        self.assertFalse(joinable('anything:else'))
        self.assertFalse(joinable(''))
        self.assertFalse(joinable(None))
        self.assertFalse(joinable({'room': 'x'}))
        self.assertFalse(joinable('a' * 200))
        self.assertTrue(joinable(siteapp.MEDICAL_ENDPOINT_EVENTS_ROOM))
        self.assertTrue(joinable('9f1c2b3a-1111-4222-8333-abcdefabcdef'))
        self.assertTrue(joinable('job_1765540000000'))
        self.assertTrue(joinable('5a2c7d10-aaaa-bbbb-cccc-0123456789ab-u1'))


if __name__ == '__main__':
    unittest.main()
