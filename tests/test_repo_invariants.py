import ast
import dataclasses
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import worker
from gst_worker import (
    config as gst_config,
    connection_tests as gst_connection_tests,
    gemini as gst_gemini,
    logs as gst_logs,
    queue as gst_queue,
    tmdb as gst_tmdb,
    translation as gst_translation,
)
from gst_worker.job import TranslationJob
from gst_worker.runtime import RuntimeContext

ROOT = Path(__file__).resolve().parents[1]
SECRET = "super-secret-value-123"
OTHER_SECRETS = ("bazarr-secret-456", "gemini2-secret-789", "tmdb-secret-012")


def parse_module(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def imported_modules(tree: ast.Module) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add((node.module or "").lstrip("."))
    return modules


def imported_from(tree: ast.Module, module: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").lstrip(".") == module:
            names.update(alias.name for alias in node.names)
    return names


class FakeBoomHTTP:
    def __init__(self, message: str):
        self.message = message

    def get_json(self, *args, **kwargs):
        raise RuntimeError(self.message)

    def request_json(self, *args, **kwargs):
        raise RuntimeError(self.message)


class ArchitectureContractTests(unittest.TestCase):
    def test_queue_policy_is_pure_and_does_not_import_io_or_runtime_modules(self):
        modules = imported_modules(parse_module(ROOT / "gst_worker" / "queue_policy.py"))
        self.assertTrue(modules <= {"dataclasses", "datetime", "typing", "zoneinfo"})

    def test_translation_does_not_depend_on_queue_or_worker(self):
        modules = imported_modules(parse_module(ROOT / "gst_worker" / "translation.py"))
        self.assertFalse({"queue", "worker", "gst_worker.queue", "gst_worker.worker"} & modules)

    def test_http_layer_routes_queue_mutations_through_console_actions(self):
        mutations = {"enqueue_translation_jobs", "retry_failed_job", "cancel_failed_job", "delete_queue_job"}
        tree = parse_module(ROOT / "worker.py")
        self.assertFalse(mutations & imported_from(tree, "gst_worker.queue"))
        attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        self.assertFalse(mutations & attributes)
        source = (ROOT / "gst_worker" / "console.py").read_text(encoding="utf-8")
        for name in mutations:
            self.assertIn(name, source)

    def test_queue_observes_progress_only_through_translation_attempt(self):
        modules = imported_modules(parse_module(ROOT / "gst_worker" / "queue.py"))
        self.assertNotIn("translation_progress", modules)
        tree = parse_module(ROOT / "gst_worker" / "queue.py")
        self.assertEqual(
            imported_from(tree, "translation"),
            {"DailyQuotaExceededError", "ProviderUnavailableError", "UnusableOutputError"},
        )
        self.assertEqual(imported_from(tree, "translation_attempt"), {"DEFAULT_ATTEMPT"})
        source = (ROOT / "gst_worker" / "queue.py").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_ATTEMPT.progress(job)", source)
        self.assertNotIn(".partial", source)
        self.assertNotIn("progress_checkpoint", source)

    def test_runtime_context_is_the_typed_composition_seam(self):
        fields = {field.name: field for field in dataclasses.fields(RuntimeContext)}
        self.assertEqual(
            set(fields),
            {
                "queue_dir", "console", "settings", "worker", "http", "state_dir", "config_path",
                "postprocess_targets_path", "static_dir", "log_dir", "bazarr", "backups", "transport",
            },
        )
        annotations = RuntimeContext.__annotations__
        for name in fields:
            if name != "worker":
                self.assertNotEqual(annotations[name], "Any")
        source = (ROOT / "worker.py").read_text(encoding="utf-8")
        self.assertIn("RuntimeContext(", source)
        self.assertIn(".as_handler_context()", source)

    def test_creating_job_queue_handle_does_not_recover_in_processing_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            queue_dir = Path(tmp)
            (queue_dir / "processing").mkdir(parents=True)
            processing = queue_dir / "processing" / "interrupted.json"
            processing.write_text('{"job_id":"interrupted"}', encoding="utf-8")

            job_queue = gst_queue.JobQueue(str(queue_dir))
            self.assertTrue(processing.exists())
            self.assertFalse((queue_dir / "pending" / "interrupted.json").exists())

            job_queue.recover_interrupted_jobs()
            self.assertFalse(processing.exists())
            self.assertTrue((queue_dir / "pending" / "interrupted.json").exists())

    def test_enqueue_script_payload_is_dependency_free_and_network_free(self):
        script = (ROOT / "bazarr-postprocess" / "gst_enqueue.sh").read_text(encoding="utf-8")
        bash_part, payload = script.split("python3 - \"${@:5}\" <<'PY'\n", 1)
        payload = payload.rsplit("\nPY", 1)[0]
        self.assertNotRegex(bash_part, r"\b(curl|wget|nc|ncat|ssh|gst|pip|apt-get)\b")
        self.assertIn('if [ "$provider_lc" != "embeddedsubtitles" ]', bash_part)
        modules = imported_modules(ast.parse(payload))
        self.assertTrue(modules <= {"json", "os", "pathlib", "hashlib", "re", "sys", "time"})

    def test_bazarr_producer_and_worker_share_job_shape_and_path_protocol(self):
        script = (ROOT / "bazarr-postprocess" / "gst_enqueue.sh").read_text(encoding="utf-8")
        payload = script.split("python3 - \"${@:5}\" <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            queue_dir = root / "queue"
            (queue_dir / "pending").mkdir(parents=True)
            subtitle = root / "Show.ja.srt"
            subtitle.write_text("subtitle", encoding="utf-8")
            (root / "Show.en.srt").write_text("existing", encoding="utf-8")
            targets = {
                "source_languages": [{"code": "ja", "language": "Japanese", "enabled": True}],
                "target_languages": [
                    {"code": "zh", "language": "Simplified Chinese", "enabled": True},
                    {"code": "en", "language": "English", "enabled": True},
                ],
            }
            targets_path = root / "targets.json"
            targets_path.write_text(json.dumps(targets), encoding="utf-8")

            def run(provider="embeddedsubtitles", language="ja", media_args=("12", "34", "2>&1")):
                env = {
                    **os.environ,
                    "QUEUE_DIR": str(queue_dir),
                    "TARGETS_FILE": str(targets_path),
                    "SUBTITLE_PATH": str(subtitle),
                    "VIDEO_PATH": str(root / "Show.mkv"),
                    "LANGUAGE": language,
                    "PROVIDER": provider,
                }
                return subprocess.run(
                    [sys.executable, "-", *media_args],
                    input=payload,
                    env=env,
                    text=True,
                    capture_output=True,
                    check=True,
                )

            run(language="fr")
            self.assertFalse(list((queue_dir / "pending").glob("*.json")))

            run()
            jobs = list((queue_dir / "pending").glob("*.json"))
            self.assertEqual(len(jobs), 1)
            job = json.loads(jobs[0].read_text(encoding="utf-8"))
            expected_output = gst_queue.target_output_path(str(subtitle), "zh", source_code="ja")
            self.assertEqual(job["output_path"], expected_output)
            self.assertEqual(job["job_id"], gst_queue.job_id_for(str(subtitle), expected_output, "zh"))
            self.assertTrue((job["media_type"], job["series_id"], job["media_id"]) == ("series", "12", "34"))
            self.assertEqual(job["source_code"], "ja")
            self.assertEqual(job["target_code"], "zh")
            self.assertTrue(set(job) <= set(TranslationJob.__annotations__))

            before = jobs[0].stat().st_mtime_ns
            run()
            self.assertEqual(list((queue_dir / "pending").glob("*.json")), jobs)
            self.assertEqual(jobs[0].stat().st_mtime_ns, before)


class ConfigAndDeploymentContractTests(unittest.TestCase):
    def test_settings_form_fields_match_default_app_config(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        match = re.search(r'<section id="view-settings" class="view"[^>]*>(.*?)\n    </section>', html, re.S)
        self.assertIsNotNone(match)
        names = set(re.findall(r'name="(\w+)"', match.group(1)))
        self.assertEqual(names | {"source_languages", "target_languages"}, set(gst_config.DEFAULT_APP_CONFIG))

    def test_environment_defaults_agree_with_code_and_compose(self):
        env_text = (ROOT / ".env.example").read_text(encoding="utf-8")
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        env = dict(re.findall(r"^([A-Z0-9_]+)=(.*)$", env_text, re.M))
        expected = {
            "GST_MODEL": gst_config.DEFAULT_APP_CONFIG["gst_model"],
            "GST_BATCH_SIZE": str(gst_config.DEFAULT_APP_CONFIG["gst_batch_size"]),
            "GST_RETRY_BATCH_SIZE": str(gst_config.DEFAULT_APP_CONFIG["gst_retry_batch_size"]),
            "GST_TARGET_LANGUAGE": "Simplified Chinese",
            "WORKER_SLEEP_SECONDS": "15",
            "HTTP_TIMEOUT_SECONDS": "20",
            "BAZARR_URL": "http://bazarr:6767",
        }
        for key, value in expected.items():
            self.assertEqual(env.get(key), value, key)
            self.assertIn(f"{key}: ${{{key}:-{value}}}", compose, key)
            self.assertIn(f'{key}: ${{{key}:-{value}}}', compose, key)

        command = gst_translation.build_gst_command(
            "/media/Movie.en.srt", "/media/Movie.zh.srt", "", gst_settings={}
        )
        self.assertEqual(command[command.index("-l") + 1], expected["GST_TARGET_LANGUAGE"])
        self.assertEqual(command[command.index("--model") + 1], expected["GST_MODEL"])
        self.assertEqual(command[command.index("--batch-size") + 1], expected["GST_BATCH_SIZE"])

    def test_upstream_dependency_constraint_is_3x(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        dependencies = pyproject["project"]["dependencies"]
        upstream = [item for item in dependencies if item.startswith("gemini-srt-translator")]
        self.assertEqual(len(upstream), 1)
        self.assertRegex(upstream[0], r"^gemini-srt-translator>=\d+\.\d+\.\d+,<4$")

    def test_logging_rotation_is_5_mib_with_three_backups_and_utc(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(gst_logs.logging, "basicConfig") as basic:
                gst_logs.configure_logging(tmp)
            handlers = basic.call_args.kwargs["handlers"]
            rotating = [h for h in handlers if isinstance(h, gst_logs.RotatingFileHandler)]
            self.assertEqual(len(rotating), 1)
            self.assertEqual(rotating[0].maxBytes, 5 * 1024 * 1024)
            self.assertEqual(rotating[0].backupCount, 3)
            formatter = rotating[0].formatter
            self.assertIsInstance(formatter, gst_logs.UTCFormatter)
            self.assertIn("Z", formatter._fmt)
            rotating[0].close()


class SecretRedactionTests(unittest.TestCase):
    def settings(self):
        return {
            "bazarr_url": "http://bazarr:6767",
            "bazarr_api_key": OTHER_SECRETS[0],
            "gemini_api_key": SECRET,
            "gemini_api_key2": OTHER_SECRETS[1],
            "tmdb_api_key": OTHER_SECRETS[2],
        }

    def assert_no_secrets(self, text: str):
        for secret in (SECRET, *OTHER_SECRETS):
            self.assertNotIn(secret, text)

    def test_connection_test_messages_redact_configured_keys(self):
        message = (
            f"GET http://bazarr:6767/api/system/languages?X-API-KEY={OTHER_SECRETS[0]} "
            f"https://googleapis?key={SECRET} https://tmdb?api_key={OTHER_SECRETS[2]} "
            f"AIzaSyExampleToken123"
        )
        settings = self.settings()
        for kind in ("bazarr", "gemini_api_key", "gemini_api_key2", "tmdb_api_key"):
            with self.subTest(kind):
                result = gst_connection_tests.test_connection(kind, settings, FakeBoomHTTP(message))
                self.assertFalse(result["ok"])
                self.assert_no_secrets(result["message"])
                self.assertNotIn("AIzaSyExampleToken123", result["message"])
                self.assertIn("[REDACTED]", result["message"])

    def test_language_and_model_lookup_warnings_redact_keys(self):
        with self.assertLogs(level="WARNING") as captured:
            languages = gst_config.supported_languages(
                FakeBoomHTTP(f"failed key={OTHER_SECRETS[0]} url=http://x?key={OTHER_SECRETS[0]}"),
                "http://bazarr:6767",
                OTHER_SECRETS[0],
            )
            models = gst_gemini.gemini_models(
                FakeBoomHTTP(f"failed url=https://x?key={SECRET}"),
                {"gemini_api_key": SECRET},
            )
        self.assertTrue(languages)
        self.assertTrue(models)
        output = "\n".join(captured.output)
        self.assert_no_secrets(output)

    def test_tmdb_failure_warning_redacts_keys(self):
        settings = self.settings()
        http = FakeBoomHTTP(
            f"GET https://api.themoviedb.org/3/movie/1?api_key={OTHER_SECRETS[2]} "
            f"http://bazarr:6767?key={OTHER_SECRETS[0]}"
        )
        with self.assertLogs(level="WARNING") as captured:
            description = gst_tmdb.build_tmdb_description(
                {"media_type": "movie", "video_path": "{tmdb-1}", "subtitle_path": "Movie.en.srt"},
                bazarr=http,
                tmdb=http,
                bazarr_url="http://bazarr:6767",
                bazarr_api_key=OTHER_SECRETS[0],
                tmdb_api_key=OTHER_SECRETS[2],
                cache=type("Cache", (), {"get": lambda self, key: None, "set": lambda self, key, value: None, "save": lambda self: None})(),
            )
        self.assertEqual(description, "")
        self.assert_no_secrets("\n".join(captured.output))

    def test_gst_failures_and_warning_logs_redact_all_secrets(self):
        settings = {**self.settings(), "gst_retry_batch_size": 0}
        leaky = (
            f"Last error: 500 {SECRET} {OTHER_SECRETS[0]} {OTHER_SECRETS[1]} {OTHER_SECRETS[2]} "
            "AIzaSyExampleToken123"
        )
        result = type("Result", (), {"returncode": 1, "stdout": leaky, "stderr": ""})()
        with tempfile.TemporaryDirectory() as tmp:
            subtitle = Path(tmp) / "Movie.en.srt"
            subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
            with patch("gst_worker.translation.subprocess.run", return_value=result):
                with self.assertRaises(RuntimeError) as raised:
                    gst_translation.run_translation(
                        {"subtitle_path": str(subtitle), "output_path": str(Path(tmp) / "Movie.zh.srt"), "target_code": "zh"},
                        "",
                        settings,
                    )
        self.assert_no_secrets(str(raised.exception))
        self.assertNotIn("AIzaSyExampleToken123", str(raised.exception))
        self.assertIn("[REDACTED]", str(raised.exception))

        content_error = type(
            "Result",
            (),
            {"returncode": 130, "stdout": "Expected 300 lines, got 307. " + leaky, "stderr": ""},
        )()
        content_settings = {**self.settings(), "gst_retry_batch_size": 300, "gst_batch_size": 500}
        with tempfile.TemporaryDirectory() as tmp:
            subtitle = Path(tmp) / "Movie.en.srt"
            subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
            with patch("gst_worker.translation.subprocess.run", return_value=content_error):
                with self.assertLogs(level="WARNING") as captured:
                    with self.assertRaises(RuntimeError):
                        gst_translation.run_translation(
                            {"subtitle_path": str(subtitle), "output_path": str(Path(tmp) / "Movie.zh.srt"), "target_code": "zh"},
                            "",
                            content_settings,
                        )
        self.assert_no_secrets("\n".join(captured.output))
        self.assertNotIn("AIzaSyExampleToken123", "\n".join(captured.output))


class DocumentationLinkTests(unittest.TestCase):
    def test_markdown_relative_links_point_to_existing_files(self):
        ignored = {".git", ".venv", ".uv-cache", ".uv-python", "__pycache__", "state", "queue", "dist", "build"}
        for path in ROOT.rglob("*.md"):
            relative_dir = path.relative_to(ROOT).parts[:-1]
            if any(part in ignored for part in relative_dir):
                continue
            text = path.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([^)]+)\)", text):
                if target.startswith(("http://", "https://", "#", "mailto:")):
                    continue
                linked = target.split("#", 1)[0]
                if not linked:
                    continue
                with self.subTest(document=str(path.relative_to(ROOT)), target=target):
                    self.assertTrue((path.parent / linked).exists())


if __name__ == "__main__":
    unittest.main()
