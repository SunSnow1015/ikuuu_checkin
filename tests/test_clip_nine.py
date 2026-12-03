import importlib.util
import io
import json
import os
import subprocess
import sys
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from test_local_captcha import script_fixture


ROOT = Path(__file__).resolve().parents[1]
CAPTCHA_ID = "f" * 32
BASE_URL = "https://ikuuu.example"
LOT_NUMBER = "0123456789abcdef0123456789abcdef"
RESULT_FIELDS = ("lot_number", "captcha_output", "pass_token", "gen_time")


def load_module(filename, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "dont_write_bytecode", True):
        spec.loader.exec_module(module)
    return module


def credentials():
    return {
        "lot_number": LOT_NUMBER,
        "captcha_output": "synthetic-output",
        "pass_token": "synthetic-token",
        "gen_time": "1700000000",
    }


def challenge(captcha_type="icon", **extra):
    data = {
        "captcha_type": captcha_type,
        "lot_number": LOT_NUMBER,
        "imgs": "/fixtures/background.png",
        "ques": ["/fixtures/prompt.png"],
        "static_path": "/fixtures/client",
        "payload": "synthetic-payload",
        "process_token": "synthetic-process-token",
        "payload_protocol": 1,
        "pt": "0",
    }
    data.update(extra)
    return data


def nine_challenge():
    return challenge("nine", nine_nums=3)


class OfflineTestCase(unittest.TestCase):
    def setUp(self):
        self.contexts = ExitStack()
        self.addCleanup(self.contexts.close)
        self.contexts.enter_context(patch.dict(os.environ, {"IKUUU_DATA_DIR": str(ROOT)}, clear=True))
        self.contexts.enter_context(patch.object(sys, "path", list(sys.path)))
        self.request = self.contexts.enter_context(patch(
            "requests.sessions.Session.request",
            side_effect=AssertionError("Real HTTP requests are forbidden in these tests"),
        ))
        self.connect = self.contexts.enter_context(patch(
            "socket.socket.connect",
            side_effect=AssertionError("Real sockets are forbidden in these tests"),
        ))
        self.popen = self.contexts.enter_context(patch(
            "subprocess.Popen",
            side_effect=AssertionError("Real subprocesses are forbidden in these tests"),
        ))
        for blocked in (self.request, self.connect, self.popen):
            self.addCleanup(blocked.assert_not_called)


class ClipNinePureTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.clip = load_module("clip_nine.py", "clip_nine_tests")

    def test_import_does_not_pull_heavy_optional_dependencies(self):
        for heavy in ("onnxruntime", "transformers"):
            self.assertNotIn(heavy, sys.modules)

    def test_select_cells_returns_top_k_when_margin_clears_gate(self):
        sims = [0.9, 0.1, 0.8, 0.2, 0.7, 0.3, 0.4, 0.5, 0.6]
        self.assertEqual(self.clip.select_cells(sims, 3, 0.02), [0, 2, 4])

    def test_select_cells_abstains_when_margin_below_gate(self):
        sims = [0.9, 0.1, 0.8, 0.2, 0.7, 0.3, 0.4, 0.5, 0.69]
        self.assertIsNone(self.clip.select_cells(sims, 3, 0.02))

    def test_select_cells_gate_is_inclusive_at_threshold(self):
        sims = [0.9, 0.1, 0.8, 0.2, 0.7, 0.3, 0.4, 0.5, 0.68]
        # 用实际浮点差作阈值，避免 0.7-0.68 的二进制误差把“等于阈值”写成“低于阈值”。
        self.assertEqual(self.clip.select_cells(sims, 3, sims[4] - sims[8]), [0, 2, 4])

    def test_cell_centers_maps_indices_to_grid_centers(self):
        self.assertEqual(
            self.clip.cell_centers([0, 4, 8], (300, 300)),
            [(50.0, 50.0), (150.0, 150.0), (250.0, 250.0)],
        )

    def test_available_is_false_without_model_files(self):
        with TemporaryDirectory() as empty:
            self.assertFalse(self.clip.available(empty))
        self.assertFalse(self.clip.available(None))


class LocalCaptchaNineTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.protocol = load_module("geetest_protocol.py", "geetest_protocol_nine_tests")
        with patch.dict(sys.modules, {"geetest_protocol": self.protocol}):
            self.module = load_module("local_captcha.py", "local_captcha_nine_tests")
        self.session = Mock()
        self.session.headers = {}

    def make_solver(self, **kwargs):
        with patch.object(self.module.requests, "Session", return_value=self.session):
            solver = self.module.LocalCaptcha(CAPTCHA_ID, BASE_URL, timeout_seconds=120, **kwargs)
        self.addCleanup(solver.close)
        return solver

    def fake_clip(self, available=True, points=None):
        fake = types.ModuleType("clip_nine")
        fake.available = Mock(return_value=available)
        recognizer = Mock()
        recognizer.recognize.return_value = (
            points if points is not None else [(50, 50), (150, 150), (250, 250)],
            (300, 300),
        )
        fake.NineClip = Mock(return_value=recognizer)
        return fake, recognizer

    def test_default_off_still_rejects_nine_before_fetching_assets(self):
        solver = self.make_solver()
        with patch.object(solver, "call_api", return_value=nine_challenge()):
            with patch.object(solver, "fetch") as fetch:
                with self.assertRaises(self.protocol.ProtocolError):
                    solver.load()
        fetch.assert_not_called()

    def test_clip_enabled_but_unavailable_still_rejects_nine(self):
        solver = self.make_solver(nine_solver="clip", clip_model_dir="/missing")
        fake, _ = self.fake_clip(available=False)
        with patch.dict(sys.modules, {"clip_nine": fake}):
            with patch.object(solver, "call_api", return_value=nine_challenge()):
                with patch.object(solver, "fetch") as fetch:
                    with self.assertRaises(self.protocol.ProtocolError):
                        solver.load()
        fetch.assert_not_called()

    def test_clip_enabled_and_available_accepts_nine(self):
        solver = self.make_solver(nine_solver="clip", clip_model_dir="/models")
        fake, _ = self.fake_clip(available=True)
        with patch.dict(sys.modules, {"clip_nine": fake}):
            with patch.object(solver, "call_api", return_value=nine_challenge()):
                loaded = solver.load()
        self.assertEqual(loaded["captcha_type"], "nine")
        fake.available.assert_called_once_with("/models")

    def test_recognize_nine_dispatches_to_clip_with_nine_nums(self):
        solver = self.make_solver(nine_solver="clip", clip_model_dir="/models")
        fake, recognizer = self.fake_clip()
        with patch.dict(sys.modules, {"clip_nine": fake}):
            with patch.object(solver, "fetch", side_effect=[b"bg", b"prompt"]):
                result = solver.recognize(nine_challenge())
        self.assertEqual(result, ([(50, 50), (150, 150), (250, 250)], (300, 300)))
        fake.NineClip.assert_called_once_with("/models")
        recognizer.recognize.assert_called_once_with(b"bg", b"prompt", 3)

    def prepare_verify(self, solver, response):
        fetch = self.contexts.enter_context(patch.object(solver, "fetch", return_value=script_fixture().encode()))
        make_w = self.contexts.enter_context(patch.object(self.module, "make_w", return_value="synthetic-w"))
        api = self.contexts.enter_context(patch.object(solver, "call_api", return_value=response))
        return fetch, make_w, api

    def test_verify_nine_accepts_nine_nums_points_with_single_prompt(self):
        solver = self.make_solver(nine_solver="clip", clip_model_dir="/models")
        _, make_w, api = self.prepare_verify(solver, {"result": "success", "seccode": credentials()})
        points = [(50, 50), (150, 150), (250, 250)]
        result = solver.verify(nine_challenge(), points, (300, 300), 250)
        self.assertEqual(result, credentials())
        make_w.assert_called_once()
        api.assert_called_once()

    def test_verify_nine_rejects_wrong_point_count(self):
        solver = self.make_solver(nine_solver="clip", clip_model_dir="/models")
        _, make_w, api = self.prepare_verify(solver, {"result": "success", "seccode": credentials()})
        for points in ([(50, 50)], [(50, 50), (150, 150)], [(50, 50)] * 4):
            with self.subTest(count=len(points)):
                with self.assertRaises(self.protocol.ProtocolError):
                    solver.verify(nine_challenge(), points, (300, 300), 250)
        make_w.assert_not_called()
        api.assert_not_called()


class WorkerNineDependencyTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.protocol = load_module("geetest_protocol.py", "geetest_protocol_nine_worker_tests")
        with patch.dict(sys.modules, {"geetest_protocol": self.protocol}):
            self.module = load_module("local_captcha.py", "local_captcha_nine_worker_tests")

    def run_worker(self, config, data, blocked_module):
        session = Mock()
        session.headers = {}
        with patch.object(self.module.requests, "Session", return_value=session):
            with patch.object(self.module.LocalCaptcha, "call_api", return_value=data):
                with patch.object(self.module.LocalCaptcha, "fetch", return_value=b"image"):
                    with patch.dict(sys.modules, {blocked_module: None}):
                        with patch.object(sys, "stdin", io.StringIO(json.dumps(config))):
                            return self.module.worker()

    def test_missing_clip_dependency_points_to_optional_requirements(self):
        config = {"captcha_id": CAPTCHA_ID, "base_url": BASE_URL, "timeout_seconds": 30,
                  "max_attempts": 1, "nine_solver": "clip", "clip_model_dir": "/models"}
        result = self.run_worker(config, nine_challenge(), "clip_nine")
        self.assertNotIn("solution", result)
        self.assertIn("requirements-clip.txt", result["error"])

    def test_missing_base_dependency_does_not_mention_clip(self):
        config = {"captcha_id": CAPTCHA_ID, "base_url": BASE_URL, "timeout_seconds": 30, "max_attempts": 1}
        result = self.run_worker(config, challenge("icon"), "captcha_images")
        self.assertNotIn("solution", result)
        self.assertIn("requirements-local.txt", result["error"])
        self.assertNotIn("requirements-clip", result["error"])


class ConfigNineTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        with patch.dict(sys.modules, {"notify": types.SimpleNamespace(send=Mock())}):
            with patch("os.makedirs"):
                self.module = load_module("auto_check_in_ikuuu.py", "ikuuu_nine_config_tests")

    def test_nine_defaults_to_off(self):
        solver = self.module.get_login_opts()["captcha_solver"]
        self.assertEqual(solver["nine"], "off")

    def test_nine_env_enables_clip_and_model_dir(self):
        with patch.dict(os.environ, {"IKUUU_CAPTCHA_NINE": "clip", "IKUUU_CLIP_MODEL": "/models"}):
            solver = self.module.get_login_opts()["captcha_solver"]
        self.assertEqual(solver["nine"], "clip")
        self.assertEqual(solver["clip_model_dir"], "/models")

    def test_worker_config_passes_nine_settings(self):
        completed = subprocess.CompletedProcess(["mock"], 0, json.dumps({"solution": credentials()}), "")
        with patch.object(self.module.subprocess, "run", return_value=completed) as run:
            self.module.solve_captcha_local(
                BASE_URL, CAPTCHA_ID, {},
                {"timeout_seconds": 7, "max_attempts": 2, "nine": "clip", "clip_model_dir": "/models"},
            )
        config = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(config["nine_solver"], "clip")
        self.assertEqual(config["clip_model_dir"], "/models")


if __name__ == "__main__":
    unittest.main()