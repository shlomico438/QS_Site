#!/usr/bin/env python3
"""Movie burn status must survive multi-instance AWS and RunPod-wrapped callbacks."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


class MergeBurnInfoTests(unittest.TestCase):
    def test_completed_on_disk_wins_over_processing_in_memory(self):
        from siteapp import _merge_burn_info

        mem = {"status": "processing", "runpod_run_id": "rp-1", "updated_at": 10}
        disk = {"status": "completed", "output_s3_key": "users/u/output/v.mp4", "updated_at": 5}
        merged = _merge_burn_info(mem, disk)
        self.assertEqual(merged["status"], "completed")
        self.assertEqual(merged["output_s3_key"], "users/u/output/v.mp4")
        self.assertEqual(merged["runpod_run_id"], "rp-1")


class ParseBurnCallbackTaskIdTests(unittest.TestCase):
    def test_prefers_nested_task_id_over_runpod_envelope_id(self):
        from siteapp import _parse_burn_callback_task_id

        body = {
            "id": "runpod-job-111",
            "status": "COMPLETED",
            "output": {
                "task_id": "5fd95f3d-0b8b-4007-9f8a-1c67c38b8f78",
                "status": "completed",
                "output_s3_key": "users/u/output/v.mp4",
            },
        }
        self.assertEqual(
            _parse_burn_callback_task_id(body),
            "5fd95f3d-0b8b-4007-9f8a-1c67c38b8f78",
        )

    def test_maps_runpod_envelope_id_when_output_lacks_task_id(self):
        import siteapp

        siteapp.burn_tasks["our-task"] = {"runpod_run_id": "runpod-job-222", "status": "processing"}
        try:
            self.assertEqual(
                siteapp._parse_burn_callback_task_id({
                    "id": "runpod-job-222",
                    "status": "COMPLETED",
                    "output": {"output_s3_key": "users/u/output/v.mp4"},
                }),
                "our-task",
            )
        finally:
            siteapp.burn_tasks.pop("our-task", None)


class ReconcileBurnTaskTests(unittest.TestCase):
    def test_marks_completed_when_output_object_is_fresh(self):
        import siteapp

        task_id = "task-s3"
        info = {
            "status": "processing",
            "bucket": "qs-bucket",
            "output_s3_key": "users/u/output/v_with_subtitles.mp4",
            "started_at": 1_000.0,
            "user_id": "u",
        }
        siteapp.burn_tasks[task_id] = dict(info)
        try:
            with patch.object(siteapp, "_s3_object_is_fresh", return_value=True), patch.object(
                siteapp, "_persist_burn_task_s3"
            ):
                out = siteapp._reconcile_burn_task(task_id, info)
            self.assertEqual(out["status"], "completed")
            self.assertEqual(out["output_s3_key"], "users/u/output/v_with_subtitles.mp4")
        finally:
            siteapp.burn_tasks.pop(task_id, None)

    def test_marks_failed_when_runpod_job_failed(self):
        import siteapp

        task_id = "task-rp-fail"
        info = {
            "status": "processing",
            "bucket": "qs-bucket",
            "output_s3_key": "users/u/output/v_with_subtitles.mp4",
            "started_at": 1_000.0,
            "runpod_run_id": "rp-fail",
            "endpoint_id": "cpu-ep",
        }
        siteapp.burn_tasks[task_id] = dict(info)
        try:
            with patch.object(siteapp, "_s3_object_is_fresh", return_value=False), patch.object(
                siteapp, "_fetch_runpod_job_status", return_value=("FAILED", {}, "ffmpeg crashed")
            ), patch.object(siteapp, "_persist_burn_task_s3"):
                out = siteapp._reconcile_burn_task(task_id, info)
            self.assertEqual(out["status"], "failed")
            self.assertIn("ffmpeg crashed", out.get("error") or "")
        finally:
            siteapp.burn_tasks.pop(task_id, None)


class BurnCallbackBaseTests(unittest.TestCase):
    def test_simulation_uses_request_host_not_production_public_base(self):
        import siteapp

        req = SimpleNamespace(
            url_root="http://qu-sim.ecs.eu-north-1.on.aws/",
            host="qu-sim.ecs.eu-north-1.on.aws",
            headers={"X-Forwarded-Proto": "https"},
        )
        with patch.object(siteapp, "SIMULATION_MODE", True), patch.dict(
            "os.environ",
            {"PUBLIC_BASE_URL": "https://www.getquickscribe.com", "SIMULATION_PUBLIC_BASE_URL": ""},
            clear=False,
        ):
            self.assertEqual(
                siteapp._burn_callback_base(req),
                "https://qu-sim.ecs.eu-north-1.on.aws",
            )


class BurnEngineTests(unittest.TestCase):
    def test_prefers_ecs_over_runpod_and_lambda(self):
        import siteapp

        with patch.object(siteapp, "SIMULATION_MODE", False), patch.dict(
            "os.environ",
            {
                "BURN_ECS_TASK_DEFINITION": "quickscribe-burn-subtitles",
                "BURN_ECS_SUBNETS": "subnet-aaa",
                "BURN_LAMBDA_FUNCTION_NAME": "quickscribe-burn-subtitles",
                "RUNPOD_API_KEY": "k",
                "RUNPOD_CPU_ENDPOINT_ID": "cpu-ep",
            },
            clear=False,
        ):
            self.assertEqual(siteapp._burn_engine(), "ecs")

    def test_falls_back_to_runpod_without_ecs(self):
        import siteapp

        with patch.object(siteapp, "SIMULATION_MODE", False), patch.object(
            siteapp, "RUNPOD_API_KEY", "k"
        ), patch.object(siteapp, "RUNPOD_CPU_ENDPOINT_ID", "cpu-ep"), patch.dict(
            "os.environ",
            {
                "BURN_ECS_TASK_DEFINITION": "",
                "BURN_ECS_SUBNETS": "",
                "BURN_LAMBDA_FUNCTION_NAME": "",
                "BURN_LAMBDA_FUNCTION_ARN": "",
            },
            clear=False,
        ):
            self.assertEqual(siteapp._burn_engine(), "runpod")

    def test_prefers_runpod_over_koyeb_when_both_enabled(self):
        import siteapp

        with patch.object(siteapp, "SIMULATION_MODE", False), patch.object(
            siteapp, "RUNPOD_API_KEY", "k"
        ), patch.object(siteapp, "RUNPOD_CPU_ENDPOINT_ID", "cpu-ep"), patch.dict(
            "os.environ",
            {
                "BURN_ON_KOYEB": "true",
                "BURN_ECS_TASK_DEFINITION": "",
                "BURN_ECS_SUBNETS": "",
                "BURN_LAMBDA_FUNCTION_NAME": "",
                "BURN_LAMBDA_FUNCTION_ARN": "",
            },
            clear=False,
        ):
            self.assertEqual(siteapp._burn_engine(), "runpod")

    def test_uses_koyeb_only_when_runpod_is_unavailable(self):
        import siteapp

        with patch.object(siteapp, "SIMULATION_MODE", False), patch.object(
            siteapp, "RUNPOD_API_KEY", ""
        ), patch.object(siteapp, "RUNPOD_CPU_ENDPOINT_ID", ""), patch.object(
            siteapp, "RUNPOD_MOVIE_ENDPOINT_ID", ""
        ), patch.object(siteapp, "RUNPOD_ENDPOINT_ID", ""), patch.dict(
            "os.environ",
            {
                "BURN_ON_KOYEB": "true",
                "BURN_ECS_TASK_DEFINITION": "",
                "BURN_ECS_SUBNETS": "",
                "BURN_LAMBDA_FUNCTION_NAME": "",
                "BURN_LAMBDA_FUNCTION_ARN": "",
                "RUNPOD_API_KEY": "",
                "RUNPOD_CPU_ENDPOINT_ID": "",
                "RUNPOD_MOVIE_ENDPOINT_ID": "",
                "RUNPOD_ENDPOINT_ID": "",
                "RUNPOD_BURN_ENDPOINT_ID": "",
            },
            clear=False,
        ):
            self.assertEqual(siteapp._burn_engine(), "local")

    def test_ecs_still_preferred_when_koyeb_enabled(self):
        import siteapp

        with patch.object(siteapp, "SIMULATION_MODE", False), patch.dict(
            "os.environ",
            {
                "BURN_ON_KOYEB": "true",
                "BURN_ECS_TASK_DEFINITION": "quickscribe-burn-subtitles",
                "BURN_ECS_SUBNETS": "subnet-aaa",
            },
            clear=False,
        ):
            self.assertEqual(siteapp._burn_engine(), "ecs")

    def test_falls_back_to_lambda_without_ecs_or_runpod(self):
        import siteapp

        with patch.object(siteapp, "SIMULATION_MODE", False), patch.object(
            siteapp, "RUNPOD_API_KEY", ""
        ), patch.dict(
            "os.environ",
            {
                "BURN_ECS_TASK_DEFINITION": "",
                "BURN_ECS_SUBNETS": "",
                "BURN_LAMBDA_FUNCTION_NAME": "quickscribe-burn-subtitles",
                "RUNPOD_API_KEY": "",
                "RUNPOD_CPU_ENDPOINT_ID": "",
            },
            clear=False,
        ):
            self.assertEqual(siteapp._burn_engine(), "lambda")


class BurnMovieSizeTests(unittest.TestCase):
    def test_half_gibibyte_stays_on_koyeb(self):
        import siteapp

        self.assertFalse(siteapp._burn_size_exceeds_koyeb(512 * 1024 * 1024))
        self.assertTrue(siteapp._burn_size_exceeds_koyeb(512 * 1024 * 1024 + 1))

    def test_oversized_movie_moves_from_koyeb_to_runpod(self):
        import siteapp

        with patch.object(siteapp, "RUNPOD_API_KEY", "k"), patch.object(
            siteapp, "RUNPOD_CPU_ENDPOINT_ID", "cpu-ep"
        ):
            self.assertEqual(
                siteapp._burn_engine_for_movie("local", 512 * 1024 * 1024 + 1),
                "runpod",
            )

    def test_small_movie_stays_on_koyeb(self):
        import siteapp

        self.assertEqual(
            siteapp._burn_engine_for_movie("local", 512 * 1024 * 1024),
            "local",
        )


class QueueBurnTaskOnRunpodTests(unittest.TestCase):
    def test_paused_endpoint_is_not_retried(self):
        import siteapp

        paused = MagicMock()
        paused.status_code = 409
        paused.text = '{"status":409,"detail":"Endpoint is paused (max_workers=0)."}'
        paused.content = b"{}"
        with patch.object(siteapp, "_prepare_burn_worker_input", return_value=({"task": "burn_subtitles"}, {})), \
             patch.object(siteapp, "_runpod_burn_endpoint_id", return_value="cpu-ep"), \
             patch.object(siteapp, "RUNPOD_API_KEY", "k"), \
             patch.object(siteapp.requests, "post", return_value=paused) as post, \
             patch.object(siteapp.time, "sleep") as sleeper:
            with self.assertRaises(RuntimeError) as raised:
                siteapp._queue_burn_task_on_runpod(
                    task_id="t-paused",
                    input_s3_key="users/anonymous/input/clip.mp4",
                    segments=[{"start": 0, "end": 1, "text": "sample"}],
                    user_id="anonymous",
                    callback_url="https://example.test/callback",
                )
        self.assertIn("paused", str(raised.exception).lower())
        self.assertEqual(post.call_count, 1)
        sleeper.assert_not_called()


class QueueBurnTaskOnEcsTests(unittest.TestCase):
    def test_run_task_receives_burn_payload_env(self):
        import siteapp

        fake_ecs = MagicMock()
        fake_ecs.run_task.return_value = {
            "tasks": [{"taskArn": "arn:aws:ecs:eu-north-1:123:task/default/abc"}],
            "failures": [],
        }
        worker_input = {
            "task": "burn_subtitles",
            "task_id": "t1",
            "input_video_url": "https://example/v",
            "input_srt_url": "https://example/s",
            "output_upload_url": "https://example/o",
            "output_s3_key": "users/u/output/v.mp4",
            "callback_url": "https://site/api/burn_subtitles_callback",
        }
        meta = {
            "subtitle_format": "ass",
            "output_s3_key": "users/u/output/v.mp4",
            "bucket": "qs-bucket",
            "user_id": "u",
            "started_at": 1.0,
        }
        with patch.dict(
            "os.environ",
            {
                "BURN_ECS_CLUSTER": "default",
                "BURN_ECS_TASK_DEFINITION": "quickscribe-burn-subtitles",
                "BURN_ECS_SUBNETS": "subnet-a,subnet-b",
                "BURN_ECS_SECURITY_GROUPS": "sg-1",
                "BURN_ECS_ASSIGN_PUBLIC_IP": "ENABLED",
                "BURN_ECS_CONTAINER_NAME": "burn",
                "AWS_REGION": "eu-north-1",
            },
            clear=False,
        ), patch.object(
            siteapp, "_prepare_burn_worker_input", return_value=(worker_input, meta)
        ), patch.object(siteapp, "_save_burn_task"), patch(
            "boto3.client", return_value=fake_ecs
        ), patch.object(siteapp.threading, "Thread"):
            siteapp._queue_burn_task_on_ecs(
                task_id="t1",
                input_s3_key="users/u/input/v.mp4",
                segments=[{"text": "hi"}],
                user_id="u",
                callback_url="https://site/api/burn_subtitles_callback",
            )

        kwargs = fake_ecs.run_task.call_args.kwargs
        self.assertEqual(kwargs["cluster"], "default")
        self.assertEqual(kwargs["taskDefinition"], "quickscribe-burn-subtitles")
        self.assertNotIn("launchType", kwargs)
        cps = kwargs["capacityProviderStrategy"]
        self.assertEqual(cps[0]["capacityProvider"], "FARGATE_SPOT")
        self.assertEqual(cps[1]["capacityProvider"], "FARGATE")
        awsvpc = kwargs["networkConfiguration"]["awsvpcConfiguration"]
        self.assertEqual(awsvpc["subnets"], ["subnet-a", "subnet-b"])
        self.assertEqual(awsvpc["securityGroups"], ["sg-1"])
        env = {
            e["name"]: e["value"]
            for e in kwargs["overrides"]["containerOverrides"][0]["environment"]
        }
        self.assertIn("BURN_TASK_JSON", env)
        self.assertEqual(env["BURN_ENGINE"], "ecs")
        self.assertIn('"task_id":"t1"', env["BURN_TASK_JSON"])


class QueueBurnTaskOnKoyebTests(unittest.TestCase):
    def test_local_burn_runs_off_the_gevent_threadpool(self):
        import siteapp

        with patch.object(siteapp, "_resolve_ffmpeg", return_value="ffmpeg"), \
             patch.object(siteapp, "_save_burn_task"), \
             patch.object(siteapp, "_spawn_background_os_task") as hub_pool, \
             patch.object(siteapp, "_spawn_background_real_os_thread") as real_thread:
            siteapp._queue_burn_task_on_koyeb(
                task_id="task-local",
                input_s3_key="users/anonymous/input/clip.mp4",
                segments=[{"start": 0, "end": 1, "text": "sample"}],
                user_id="anonymous",
                callback_url="",
            )
        real_thread.assert_called_once()
        self.assertIs(real_thread.call_args.args[0], siteapp._run_burn_task)
        hub_pool.assert_not_called()


class BurnServerDispatchOrderTests(unittest.TestCase):
    def setUp(self):
        import siteapp

        self.siteapp = siteapp
        self.client = siteapp.app.test_client()
        self._sim = siteapp.SIMULATION_MODE
        siteapp.SIMULATION_MODE = False
        self._tasks = dict(siteapp.burn_tasks)
        siteapp.burn_tasks.clear()

    def tearDown(self):
        self.siteapp.SIMULATION_MODE = self._sim
        self.siteapp.burn_tasks.clear()
        self.siteapp.burn_tasks.update(self._tasks)

    def _guest_body(self):
        return {
            "input_s3_key": "users/anonymous/input/clip.mp4",
            "segments": [{"start": 0, "end": 1, "text": "sample"}],
            "userId": "anonymous",
        }

    def test_site_burn_dispatches_to_runpod_before_koyeb(self):
        siteapp = self.siteapp
        with patch.object(siteapp, "_burn_input_size_bytes", return_value=12), \
             patch.object(siteapp, "_persist_burn_task_s3"), \
             patch.object(siteapp, "_load_burn_task_s3", return_value={}), \
             patch.object(siteapp, "_burn_ecs_configured", return_value=False), \
             patch.object(siteapp, "_burn_use_runpod", return_value=True), \
             patch.object(siteapp, "_burn_on_koyeb", return_value=True), \
             patch.object(siteapp, "_burn_allow_local_fallback", return_value=True), \
             patch.object(siteapp, "_burn_lambda_function_name", return_value=""), \
             patch.object(siteapp, "_runpod_burn_endpoint_id", return_value="cpu-ep"), \
             patch.object(siteapp, "_queue_burn_task_on_runpod") as runpod_queue, \
             patch.object(siteapp, "_queue_burn_task_on_koyeb") as koyeb_queue:
            response = self.client.post("/api/burn_subtitles_server", json=self._guest_body())
        self.assertEqual(response.status_code, 202)
        payload = response.get_json()
        self.assertEqual(payload["mode"], "runpod")
        runpod_queue.assert_called_once()
        koyeb_queue.assert_not_called()

    def test_site_burn_falls_back_to_koyeb_after_runpod_dispatch_fails(self):
        siteapp = self.siteapp
        with patch.object(siteapp, "_burn_input_size_bytes", return_value=12), \
             patch.object(siteapp, "_persist_burn_task_s3"), \
             patch.object(siteapp, "_load_burn_task_s3", return_value={}), \
             patch.object(siteapp, "_burn_ecs_configured", return_value=False), \
             patch.object(siteapp, "_burn_use_runpod", return_value=True), \
             patch.object(siteapp, "_burn_on_koyeb", return_value=True), \
             patch.object(siteapp, "_burn_allow_local_fallback", return_value=True), \
             patch.object(siteapp, "_burn_lambda_function_name", return_value=""), \
             patch.object(siteapp, "_queue_burn_task_on_runpod", side_effect=RuntimeError("runpod down")), \
             patch.object(siteapp, "_queue_burn_task_on_koyeb") as koyeb_queue:
            response = self.client.post("/api/burn_subtitles_server", json=self._guest_body())
        self.assertEqual(response.status_code, 202)
        payload = response.get_json()
        self.assertEqual(payload["mode"], "koyeb")
        self.assertEqual(payload["fallback_from"], "runpod")
        koyeb_queue.assert_called_once()


if __name__ == "__main__":
    unittest.main()
