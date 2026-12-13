"""Regression checks for the QuickScribe application controls."""
from copy import deepcopy
import os
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import siteapp


class SecurityQsTests(unittest.TestCase):
    def setUp(self):
        self.client = siteapp.app.test_client()
        self._sim = siteapp.SIMULATION_MODE
        self.enterContext(patch.dict(os.environ))
        os.environ.pop('GPU_CALLBACK_SECRET', None)

    def tearDown(self):
        siteapp.SIMULATION_MODE = self._sim
        siteapp.job_results_cache.pop('job-owned', None)
        siteapp.pending_job_info.pop('job-owned', None)

    @patch.object(siteapp, '_s3_boto_client')
    def test_presign_rejects_unscoped_and_unowned_keys(self, storage):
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
        for response in (open_key, owned, medical_guest):
            self.assertEqual(set(response.get_json()), {'error'})
        storage.assert_not_called()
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
        before = deepcopy(siteapp.job_results_cache['job-owned'])
        blocked = self.client.get('/api/check_status/job-owned')
        self.assertEqual(blocked.status_code, 401)
        self.assertEqual(blocked.get_json(), {'error': 'Authorization required'})
        self.assertEqual(siteapp.job_results_cache['job-owned'], before)
        with patch.object(siteapp, '_supabase_user_id_from_request', return_value='owner-1'):
            allowed = self.client.get('/api/check_status/job-owned')
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.get_json().get('segments'), [{'text': 'private'}])

    @patch.object(siteapp.socketio, 'emit')
    def test_worker_callback_and_debug_routes_fail_closed(self, emit):
        siteapp.SIMULATION_MODE = False
        cached = {'x': {'status': 'pending', 'user_id': 'synthetic-owner'}}
        self.enterContext(patch.object(siteapp, 'job_results_cache', deepcopy(cached)))
        self.enterContext(patch.object(siteapp, 'pending_job_info', deepcopy(cached)))
        self.assertEqual(self.client.post('/api/gpu_callback', json={'jobId': 'x'}).status_code, 401)
        self.assertEqual(self.client.post('/api/gpu_started', json={'jobId': 'x'}).status_code, 401)
        self.assertEqual(self.client.get('/api/debug_job/x').status_code, 404)
        self.assertEqual(self.client.post('/api/start_process').status_code, 404)
        os.environ['GPU_CALLBACK_SECRET'] = 'test-callback-secret'
        wrong = self.client.post('/api/gpu_callback?token=nope', json={'jobId': 'x'})
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(siteapp.job_results_cache, cached)
        self.assertEqual(siteapp.pending_job_info, cached)
        emit.assert_not_called()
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

    @patch.object(siteapp, '_s3_boto_client')
    def test_upload_and_storage_routes_do_not_trust_body_user_id(self, storage):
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
        storage.assert_not_called()

    @patch.object(siteapp, '_get_transcript_json_from_s3', return_value={})
    def test_save_job_result_requires_the_key_owner(self, read):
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
            read.assert_not_called()
            with patch.object(siteapp, '_supabase_user_id_from_request', return_value=victim):
                ok = self.client.post('/api/save_job_result', json=body)
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(put.call_args.args[:2], (victim, victim_key))
            guest = self.client.post('/api/save_job_result', json={
                'userId': 'anonymous',
                'input_s3_key': 'users/anonymous/input/g.mp4',
                'segments': [{'text': 'guest'}],
            })
            self.assertEqual(guest.status_code, 200)
            self.assertEqual(put.call_args.args[:2], ('anonymous', 'users/anonymous/input/g.mp4'))
            put.reset_mock()
            read.reset_mock()
            medical_forged = self.client.post('/api/save_job_result', json={
                'userId': victim,
                'input_s3_key': f'raw-audio/users/{victim}/x.webm',
                'isMedical': True,
                'segments': [{'text': 'forged'}],
            })
            self.assertIn(medical_forged.status_code, (401, 403))
            put.assert_not_called()
            read.assert_not_called()

    @patch.object(siteapp, '_charge_job_credits')
    def test_charge_job_credits_uses_the_signed_in_user_only(self, charge):
        victim = '11111111-1111-1111-1111-111111111111'
        attacker = '22222222-2222-2222-2222-222222222222'
        body = {'userId': victim, 'jobId': 'job-x', 'input_s3_key': f'users/{victim}/input/a.mp4'}
        self.assertEqual(self.client.post('/api/charge_job_credits', json=body).status_code, 401)
        with patch.object(siteapp, '_supabase_user_id_from_request', return_value=attacker):
            self.assertEqual(self.client.post('/api/charge_job_credits', json=body).status_code, 403)
        charge.assert_not_called()

    def test_recording_queries_keep_owner_filter_across_batches(self):
        # Inspect request construction only. No real service key or database.
        owner = 'synthetic-owner'
        ids = [f'record-{n}' for n in range(81)]
        for helper, verb in (
            (siteapp._supabase_fetch_jobs_for_delete, 'get'),
            (siteapp._supabase_delete_jobs_by_ids, 'delete'),
        ):
            with self.subTest(verb=verb), patch.object(siteapp.requests, verb) as send:
                send.return_value.status_code = 200
                send.return_value.text = '[]'
                send.return_value.json.return_value = []
                helper('https://db.invalid', {}, owner, ids)
                self.assertEqual(send.call_count, 2)
                for call, batch in zip(send.call_args_list, (ids[:80], ids[80:])):
                    query = parse_qs(urlsplit(call.args[0]).query)
                    self.assertEqual(query['user_id'], ['eq.' + owner])
                    self.assertEqual(query['id'], ['in.(' + ','.join(batch) + ')'])

    def test_chat_requests_opt_out_of_storage(self):
        for complete in (siteapp._openai_chat_json_completion, siteapp._openai_chat_text_completion):
            with self.subTest(helper=complete.__name__), patch.object(siteapp.requests, 'post') as send:
                send.return_value.status_code = 200
                send.return_value.json.return_value = {'choices': [{'message': {'content': '{}'}}]}
                with patch.dict(os.environ, {'GPT_API_KEY': 'offline-placeholder'}):
                    complete('synthetic instructions', 'synthetic note', timeout_sec=60)
                send.assert_called_once()
                self.assertIs(send.call_args.kwargs['json']['store'], False)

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
