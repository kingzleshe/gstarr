import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import worker
from gst_worker import queue, queue_policy, translation

PRIMARY = "gemini-3.8-flash"
FALLBACK = "gemini-3.5-flash-lite"
MODELS = (PRIMARY, FALLBACK)
# A quota error at t=1000 (Dec 31 1969, 16:16 PST) waits for the next Pacific midnight.
QUOTA_RESET = queue_policy.daily_quota_retry_at(1000)


class ModelPolicyTests(unittest.TestCase):
    def test_configured_models_drop_empty_and_duplicate_fallback(self):
        self.assertEqual(queue_policy.configured_models(PRIMARY, FALLBACK), MODELS)
        self.assertEqual(queue_policy.configured_models(PRIMARY, ""), (PRIMARY,))
        self.assertEqual(queue_policy.configured_models(PRIMARY, PRIMARY), (PRIMARY,))

    def test_select_model_prefers_primary_unless_fallback_requested_or_primary_paused(self):
        self.assertEqual(queue_policy.select_model(MODELS, set()), PRIMARY)
        self.assertEqual(queue_policy.select_model(MODELS, set(), prefer_fallback=True), FALLBACK)
        self.assertEqual(queue_policy.select_model(MODELS, {PRIMARY}), FALLBACK)
        self.assertEqual(queue_policy.select_model(MODELS, {FALLBACK}, prefer_fallback=True), PRIMARY)
        self.assertIsNone(queue_policy.select_model(MODELS, {PRIMARY, FALLBACK}))

    def test_daily_quota_waits_for_the_next_pacific_midnight(self):
        def utc(text):
            return datetime.fromisoformat(text).timestamp()

        margin = queue_policy.DAILY_QUOTA_RESET_MARGIN_SECONDS
        self.assertEqual(QUOTA_RESET, utc("1970-01-01T08:00:00+00:00") + margin)
        # Winter (PST, UTC-8) and summer (PDT, UTC-7).
        self.assertEqual(queue_policy.daily_quota_retry_at(utc("2026-12-13T07:59:00+00:00")),
                         utc("2026-12-13T08:00:00+00:00") + margin)
        self.assertEqual(queue_policy.daily_quota_retry_at(utc("2026-07-01T06:59:00+00:00")),
                         utc("2026-07-01T07:00:00+00:00") + margin)
        # Daylight saving starts and ends: the reset follows local midnight.
        self.assertEqual(queue_policy.daily_quota_retry_at(utc("2026-03-08T09:30:00+00:00")),
                         utc("2026-03-09T07:00:00+00:00") + margin)
        self.assertEqual(queue_policy.daily_quota_retry_at(utc("2026-11-01T08:30:00+00:00")),
                         utc("2026-11-02T08:00:00+00:00") + margin)
        # An error just after midnight predates the reset; one after the margin waits a day.
        self.assertEqual(queue_policy.daily_quota_retry_at(utc("2026-12-13T08:02:00+00:00")),
                         utc("2026-12-13T08:00:00+00:00") + margin)
        self.assertEqual(queue_policy.daily_quota_retry_at(utc("2026-12-13T08:06:00+00:00")),
                         utc("2026-12-14T08:00:00+00:00") + margin)

    def test_provider_retry_tries_fallback_at_once_then_backs_off(self):
        for count in range(5):
            self.assertEqual(queue_policy.provider_retry_decision(count, 0, fallback_available=True).state, "fallback")
        delays = [queue_policy.provider_retry_decision(count, 0).retry_at for count in range(4)]
        self.assertEqual(delays, [300, 900, 1800, 3600])
        self.assertEqual(queue_policy.provider_retry_decision(4, 0).state, "failed")

    def test_content_retry_switches_to_untried_models_then_backs_off(self):
        decide = queue_policy.content_retry_decision
        self.assertEqual(decide(0, 0, MODELS, [FALLBACK]), queue_policy.RetryDecision("switch-model", model=PRIMARY))
        self.assertEqual(decide(0, 0, MODELS, [PRIMARY]).model, FALLBACK)
        self.assertEqual(decide(0, 0, MODELS, [PRIMARY], paused={FALLBACK}).state, "deferred")
        delays = [decide(count, 0, MODELS, MODELS).retry_at for count in range(3)]
        self.assertEqual(delays, [1800, 7200, 21600])
        self.assertEqual(decide(3, 0, MODELS, MODELS).state, "failed")
        self.assertEqual(decide(3, 0, (PRIMARY,), [PRIMARY]).state, "failed")


class ExhaustedTranslatorRetryTests(unittest.TestCase):
    def run_with_output(self, stdout, retry_batch_size=0):
        with tempfile.TemporaryDirectory() as tmp:
            subtitle = Path(tmp) / "Movie.en.srt"
            subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
            result = type("Result", (), {"returncode": 130, "stdout": stdout, "stderr": ""})()
            with patch("gst_worker.translation.subprocess.run", return_value=result) as run:
                try:
                    translation.run_translation(
                        {"subtitle_path": str(subtitle), "output_path": str(Path(tmp) / "Movie.zh.srt"), "target_code": "zh"},
                        "",
                        {"gst_batch_size": 500, "gst_retry_batch_size": retry_batch_size},
                    )
                finally:
                    self.commands = [call.args[0] for call in run.call_args_list]

    def test_content_error_that_stopped_gst_goes_to_the_queue_even_after_an_earlier_503(self):
        with self.assertRaises(translation.UnusableOutputError) as raised:
            self.run_with_output(
                "503 UNAVAILABLE. Model is overloaded. Pausing for 60 seconds...\n"
                "Stopping script due to reaching 3 consecutive errors to prevent API quota waste. "
                "Last error: Expected 300 lines, got 307."
            )
        self.assertNotIsInstance(raised.exception, translation.ProviderUnavailableError)

    def test_empty_line_that_stopped_gst_retries_once_with_a_smaller_batch(self):
        with self.assertRaises(translation.UnusableOutputError):
            self.run_with_output(
                "Stopping script due to reaching 3 consecutive errors to prevent API quota waste. "
                "Last error: Gemini has returned an empty translation for line 130.",
                retry_batch_size=300,
            )
        batch_sizes = [command[command.index("--batch-size") + 1] for command in self.commands]
        self.assertEqual(batch_sizes, ["500", "300"])

    def test_configuration_error_that_stopped_gst_fails_without_retries(self):
        with self.assertRaisesRegex(RuntimeError, "configuration error") as raised:
            self.run_with_output(
                "Stopping script due to reaching 3 consecutive errors to prevent API quota waste. "
                "Last error: 400 INVALID_ARGUMENT. API key not valid. Please pass a valid API key.",
                retry_batch_size=300,
            )
        self.assertNotIsInstance(raised.exception, translation.UnusableOutputError)
        self.assertEqual(len(self.commands), 1)

    def test_overload_retry_exhaustion_is_deferred(self):
        with self.assertRaises(translation.ProviderUnavailableError):
            self.run_with_output("Model is still overloaded after 3 attempts. Aborting. Last error: 503")

    def test_dropped_connection_that_stopped_gst_is_deferred(self):
        with self.assertRaises(translation.ProviderUnavailableError):
            self.run_with_output(
                "Stopping script due to reaching 3 consecutive errors to prevent API quota waste. "
                "Last error: Server disconnected without sending a response."
            )

    def test_server_error_that_stopped_gst_is_deferred(self):
        with self.assertRaises(translation.ProviderUnavailableError):
            self.run_with_output(
                "Stopping script due to reaching 3 consecutive errors to prevent API quota waste. "
                "Last error: 500 INTERNAL. {'error': {'code': 500, 'message': 'Internal error encountered.'}}"
            )


class ModelFallbackQueueTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.queue_dir = str(self.root / "queue")
        self.jobs = queue.JobQueue(self.queue_dir)

    def enqueue(self, name, mtime=100):
        source = self.root / f"{name}.en.srt"
        source.write_text("subtitle", encoding="utf-8")
        os.utime(source, (100, 100))
        path = Path(queue.enqueue_translation_jobs(
            self.queue_dir, {"subtitle_path": str(source), "source_code": "en"},
            [{"code": "zh", "language": "Chinese", "enabled": True}],
        )[0])
        os.utime(path, (mtime, mtime))
        return path.stem

    def process(self, execute, now, models=MODELS):
        with patch("gst_worker.queue.time.time", return_value=now):
            return self.jobs.process_once(execute, now=now, models=models)

    def job(self, state, job_id):
        return json.loads((Path(self.queue_dir) / state / f"{job_id}.json").read_text(encoding="utf-8"))

    def test_primary_outage_continues_on_fallback_at_once(self):
        job_id = self.enqueue("movie")
        used = []

        def execute(job, update_status):
            used.append(job["gst_model"])
            if job["gst_model"] == PRIMARY:
                raise translation.ProviderUnavailableError("503 UNAVAILABLE")
            return "translated"

        self.assertTrue(self.process(execute, 1000))
        pending = self.job("pending", job_id)
        self.assertTrue(pending["use_fallback_model"])
        self.assertNotIn("retry_at", pending)
        self.assertTrue(self.process(execute, 1000))

        self.assertEqual(used, [PRIMARY, FALLBACK])
        done = self.job("done", job_id)
        self.assertEqual(done["gst_model"], FALLBACK)
        for field in ("use_fallback_model", "provider_retry_count", "last_error"):
            self.assertNotIn(field, done)

    def test_outage_on_both_models_backs_off_and_restarts_each_round_on_primary(self):
        job_id = self.enqueue("movie")
        used = []

        def execute(job, update_status):
            used.append(job["gst_model"])
            raise translation.ProviderUnavailableError("503 UNAVAILABLE")

        now = 1000
        for retry, delay in enumerate((300, 900, 1800, 3600), start=1):
            self.assertTrue(self.process(execute, now))
            self.assertTrue(self.process(execute, now))
            deferred = self.job("deferred", job_id)
            self.assertEqual((deferred["retry_at"], deferred["provider_retry_count"]), (now + delay, retry))
            self.assertNotIn("use_fallback_model", deferred)
            now += delay
        self.assertTrue(self.process(execute, now))
        self.assertTrue(self.process(execute, now))

        self.assertEqual(used, [PRIMARY, FALLBACK] * 5)
        self.assertTrue((Path(self.queue_dir) / "failed" / f"{job_id}.json").exists())

    def test_fallback_handoff_keeps_the_job_ahead_of_later_jobs(self):
        first = self.enqueue("first", mtime=100)
        self.enqueue("second", mtime=200)
        execute = Mock(side_effect=[translation.ProviderUnavailableError("503"), "translated"])

        self.assertTrue(self.process(execute, 1000))
        self.assertTrue(self.process(execute, 1000))

        self.assertEqual([call.args[0]["job_id"] for call in execute.call_args_list], [first, first])
        self.assertEqual(execute.call_args.args[0]["gst_model"], FALLBACK)

    def test_fallback_outage_fails_without_another_cycle(self):
        job_id = self.enqueue("movie")
        path = Path(self.queue_dir) / "pending" / f"{job_id}.json"
        path.write_text(json.dumps({**self.job("pending", job_id), "provider_retry_count": 4, "use_fallback_model": True}), encoding="utf-8")
        execute = Mock(side_effect=translation.ProviderUnavailableError("503 UNAVAILABLE"))

        self.assertTrue(self.process(execute, 1000))

        self.assertEqual(execute.call_args.args[0]["gst_model"], FALLBACK)
        self.assertTrue((Path(self.queue_dir) / "failed" / f"{job_id}.json").exists())

    def test_waiting_out_an_outage_holds_other_jobs(self):
        first = self.enqueue("first", mtime=100)
        second = self.enqueue("second", mtime=200)
        execute = Mock(side_effect=[translation.ProviderUnavailableError("503"), "translated", "translated"])
        primary_only = (PRIMARY,)

        self.assertTrue(self.process(execute, 1000, primary_only))
        self.assertFalse(self.process(execute, 1299, primary_only))
        self.assertEqual(execute.call_count, 1)

        self.assertTrue(self.process(execute, 1300, primary_only))
        self.assertTrue(self.process(execute, 1300, primary_only))
        self.assertEqual([call.args[0]["job_id"] for call in execute.call_args_list], [first, second, first])

    def test_daily_quota_moves_work_to_fallback_until_both_models_are_exhausted(self):
        first = self.enqueue("first", mtime=100)
        second = self.enqueue("second", mtime=200)
        execute = Mock(side_effect=[
            translation.DailyQuotaExceededError("429 daily quota"),
            translation.DailyQuotaExceededError("429 daily quota"),
        ])

        self.assertTrue(self.process(execute, 1000))
        self.assertIsNone(queue.daily_quota_pause_until(self.queue_dir, 1001))
        self.assertEqual(queue.model_quota_pauses(self.queue_dir, 1001), {PRIMARY: QUOTA_RESET})
        self.assertEqual(self.job("pending", first)["last_error"], "429 daily quota")
        with patch("gst_worker.queue.time.time", return_value=1001):
            snapshot = queue.queue_snapshot(self.queue_dir)
        self.assertEqual(snapshot["model_quota_pauses"], {PRIMARY: QUOTA_RESET})
        self.assertIsNone(snapshot["daily_quota_pause"])

        self.assertTrue(self.process(execute, 5000))
        self.assertEqual([call.args[0]["gst_model"] for call in execute.call_args_list], [PRIMARY, FALLBACK])
        self.assertEqual(queue.daily_quota_pause_until(self.queue_dir, 5001), QUOTA_RESET)
        self.assertEqual(queue.queue_snapshot(self.queue_dir)["counts"]["failed"], 2)
        self.assertTrue((Path(self.queue_dir) / "failed" / f"{second}.json").exists())

        with patch("gst_worker.queue.time.time", return_value=QUOTA_RESET):
            self.assertTrue(queue.retry_failed_job(self.queue_dir, first))
        self.assertTrue(self.process(lambda job, update: job["gst_model"], QUOTA_RESET))
        self.assertEqual(self.job("done", first)["gst_model"], PRIMARY)

    def test_switching_fallback_to_a_model_with_quota_lifts_the_pause(self):
        first = self.enqueue("first")
        execute = Mock(side_effect=translation.DailyQuotaExceededError("429 daily quota"))
        self.assertTrue(self.process(execute, 1000))
        self.assertTrue(self.process(execute, 1000))
        self.assertEqual(queue.daily_quota_pause_until(self.queue_dir, 1001), QUOTA_RESET)

        fresh = "gemini-3.6-flash-lite"
        with patch("gst_worker.queue.time.time", return_value=2000):
            # Unchanged models keep the pause; a new model with quota left lifts it.
            self.assertEqual(queue.sync_daily_quota_pause(self.queue_dir, MODELS), QUOTA_RESET)
            self.assertIsNone(queue.sync_daily_quota_pause(self.queue_dir, (PRIMARY, fresh)))
            self.assertIsNone(queue.queue_snapshot(self.queue_dir)["daily_quota_pause"])
            self.assertTrue(queue.retry_failed_job(self.queue_dir, first))
            self.assertTrue(self.jobs.process_once(lambda job, update: "translated", now=2000, models=(PRIMARY, fresh)))
        self.assertEqual(self.job("done", first)["gst_model"], fresh)

        # Switching back to two exhausted models restores the pause until the earliest expiry.
        self.assertEqual(queue.sync_daily_quota_pause(self.queue_dir, MODELS, 3000), QUOTA_RESET)

    def test_settings_update_through_worker_lifts_the_pause(self):
        execute = Mock(side_effect=translation.DailyQuotaExceededError("429 daily quota"))
        self.enqueue("first")
        self.assertTrue(self.process(execute, 1000))
        self.assertTrue(self.process(execute, 1000))
        with patch("gst_worker.queue.time.time", return_value=2000):
            qw = worker.QueueWorker(self.queue_dir, {"gst_model": PRIMARY, "gst_fallback_model": FALLBACK}, None, None)
            self.assertIsNotNone(queue.daily_quota_pause_until(self.queue_dir))
            qw.apply_settings({"gst_model": PRIMARY, "gst_fallback_model": "gemini-3.6-flash-lite"})
            self.assertIsNone(queue.daily_quota_pause_until(self.queue_dir))


class ProcessJobModelTests(unittest.TestCase):
    def test_process_job_runs_the_model_selected_by_the_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            subtitle = Path(tmp) / "Movie.en.srt"
            subtitle.write_text("subtitle", encoding="utf-8")
            job = {"subtitle_path": str(subtitle), "source_code": "en", "target_code": "zh", "gst_model": FALLBACK}
            settings = {"gst_model": PRIMARY, "bazarr_url": "", "bazarr_api_key": "", "tmdb_api_key": ""}
            with patch("worker.build_tmdb_description", return_value=""), \
                    patch("worker.refresh_bazarr"), \
                    patch.object(worker.DEFAULT_ATTEMPT, "run", return_value="translated") as run:
                worker.process_job(job, settings, None, None)

            self.assertEqual(run.call_args.args[2]["gst_model"], FALLBACK)
            self.assertEqual(settings["gst_model"], PRIMARY)


if __name__ == "__main__":
    unittest.main()


class ContentRetryQueueTests(unittest.TestCase):
    setUp = ModelFallbackQueueTests.setUp
    enqueue = ModelFallbackQueueTests.enqueue
    process = ModelFallbackQueueTests.process
    job = ModelFallbackQueueTests.job

    def unusable(self):
        return translation.UnusableOutputError(
            "gst failed with exit 130: Last error: Gemini has returned an empty translation for line 130."
        )

    def test_fallback_rejecting_content_continues_on_primary_at_once(self):
        job_id = self.enqueue("movie")
        path = Path(self.queue_dir) / "pending" / f"{job_id}.json"
        path.write_text(json.dumps({**self.job("pending", job_id), "use_fallback_model": True}), encoding="utf-8")
        used = []

        def execute(job, update_status):
            used.append(job["gst_model"])
            if job["gst_model"] == FALLBACK:
                raise self.unusable()
            return "translated"

        self.assertTrue(self.process(execute, 1000))
        pending = self.job("pending", job_id)
        self.assertNotIn("use_fallback_model", pending)
        self.assertEqual(pending["content_tried_models"], [FALLBACK])
        self.assertTrue(self.process(execute, 1000))

        self.assertEqual(used, [FALLBACK, PRIMARY])
        done = self.job("done", job_id)
        for field in ("content_tried_models", "content_retry_count", "last_error"):
            self.assertNotIn(field, done)

    def test_unusable_output_on_every_model_backs_off_then_fails(self):
        job_id = self.enqueue("movie")
        used = []

        def execute(job, update_status):
            used.append(job["gst_model"])
            raise self.unusable()

        now = 1000
        for retry, delay in enumerate((1800, 7200, 21600), start=1):
            self.assertTrue(self.process(execute, now))
            self.assertTrue(self.process(execute, now))
            deferred = self.job("deferred", job_id)
            self.assertEqual((deferred["retry_at"], deferred["content_retry_count"]), (now + delay, retry))
            self.assertEqual(deferred["deferred_reason"], "unusable-output")
            self.assertNotIn("use_fallback_model", deferred)
            now += delay
        self.assertTrue(self.process(execute, now))
        self.assertTrue(self.process(execute, now))

        self.assertEqual(used, [PRIMARY, FALLBACK] * 4)
        error = (Path(self.queue_dir) / "failed" / f"{job_id}.error").read_text(encoding="utf-8")
        self.assertIn("after 3 delayed retries", error)
        self.assertIn("empty translation for line 130", error)

    def test_unusable_output_does_not_hold_other_jobs(self):
        first = self.enqueue("first", mtime=100)
        second = self.enqueue("second", mtime=200)
        execute = Mock(side_effect=[self.unusable(), "translated"])

        self.assertTrue(self.process(execute, 1000, models=(PRIMARY,)))
        self.assertTrue(self.process(execute, 1000, models=(PRIMARY,)))

        self.assertTrue((Path(self.queue_dir) / "deferred" / f"{first}.json").exists())
        self.assertTrue((Path(self.queue_dir) / "done" / f"{second}.json").exists())

    def test_manual_retry_clears_content_retry_state(self):
        job_id = self.enqueue("movie")
        execute = Mock(side_effect=self.unusable())
        now = 1000
        while not (Path(self.queue_dir) / "failed" / f"{job_id}.json").exists():
            self.assertTrue(self.process(execute, now))
            now += 30_000
        self.assertTrue(queue.retry_failed_job(self.queue_dir, job_id))
        pending = self.job("pending", job_id)
        for field in ("content_retry_count", "content_tried_models", "retry_at", "deferred_reason", "last_error"):
            self.assertNotIn(field, pending)

