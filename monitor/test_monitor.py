from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from server import (
    Handler,
    KeyStore,
    Monitor,
    ORNITH_Q5,
    QWEN4_DFLASH_Q4,
    QWEN4_Q4,
    Runner,
    active_api_model,
    api_base_url,
    model_catalog,
    parse_prometheus_metrics,
)
from telemetry import Telemetry, llama_processes, sampled_power


class MonitorTest(unittest.TestCase):
    def test_api_model_discovery_keeps_the_configured_url_prefix(self):
        base_url = api_base_url("https://node.example.ts.net/local-llm/v1/")
        with patch("server.HTTPConnection") as connect:
            http = connect.return_value
            http.getresponse.return_value.status = 200
            http.getresponse.return_value.read.return_value = b'{"data":[null,{"id":"demo"}]}'
            self.assertEqual(active_api_model("http://100.64.0.10:10444/v1"), "demo")
            http.request.assert_called_once_with("GET", "/v1/models")
            http.close.assert_called_once()
        with patch("server.HTTPSConnection") as connect:
            http = connect.return_value
            http.getresponse.return_value.status = 200
            http.getresponse.return_value.read.return_value = b'{"data":[{"id":"demo"}]}'
            self.assertEqual(active_api_model(base_url), "demo")
            http.request.assert_called_once_with("GET", "/local-llm/v1/models")

    def test_tailnet_model_origin_requires_the_matching_https_port(self):
        handler = Handler.__new__(Handler)
        model = "node.example.ts.net:8791"
        handler.server = SimpleNamespace(origins={model: "https://" + model})
        handler.json = Mock()
        handler.headers = {
            "Host": model,
            "Origin": "https://" + model,
        }
        self.assertFalse(handler.check_origin())
        handler.headers["X-Forwarded-Proto"] = "https"
        self.assertTrue(handler.check_origin())
        handler.headers["Origin"] = "https://node.example.ts.net:8790"
        self.assertFalse(handler.check_origin())

    def test_single_tailnet_domain_origin_without_port(self):
        handler = Handler.__new__(Handler)
        host = "node.example.ts.net"
        handler.server = SimpleNamespace(origins={host: "https://" + host})
        handler.json = Mock()
        handler.headers = {"Host": host, "X-Forwarded-Proto": "https", "Origin": "https://" + host}
        self.assertTrue(handler.check_origin())
        handler.headers["X-Forwarded-Proto"] = "http"
        self.assertFalse(handler.check_origin())

    def test_direct_tailnet_origin_allows_the_configured_ip_and_port(self):
        handler = Handler.__new__(Handler)
        host = "100.64.0.10:8789"
        handler.server = SimpleNamespace(origins={host: "http://" + host})
        handler.json = Mock()
        handler.headers = {"Host": host, "Origin": "http://" + host}
        self.assertTrue(handler.check_origin())
        handler.headers["Origin"] = "http://100.64.0.10:8788"
        self.assertFalse(handler.check_origin())

    def test_library_lists_complete_split_models_once_and_skips_sidecars(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            library = root / "models"
            library.mkdir()
            outside = root / "outside.gguf"
            outside.write_bytes(b"data")
            (library / "outside.gguf").symlink_to(outside)
            for filename in (
                "regular.gguf",
                "split-00001-of-00002.gguf", "split-00002-of-00002.gguf",
                "partial-00001-of-00003.gguf", "partial-00003-of-00003.gguf",
                "mmproj-example.gguf", "downloading.gguf.partial",
                "Qwen4-35B-A3B-DFlash2-Q4_K_M.gguf",
                "dflash2-Qwen4-35B-A3B-Q8_0.gguf",
                "mtp-Qwen4-35B-A3B-Q4_0.gguf",
            ):
                (library / filename).write_bytes(b"data")
            models = model_catalog([library])
            self.assertEqual([(m["name"], m["bytes"]) for m in models], [("regular", 4), ("split", 8)])
            self.assertTrue(models[1]["id"].endswith("split-00001-of-00002.gguf"))

    def test_rapl_power_handles_wrap_and_missing_readings(self):
        with TemporaryDirectory() as temp:
            domain = Path(temp)
            energy = domain / "energy_uj"
            meter = Telemetry()
            (domain / "max_energy_range_uj").write_text("100000000")
            energy.write_text("90000000")
            self.assertIsNone(meter.power([domain], 10))
            energy.write_text("10000000")
            self.assertEqual(meter.power([domain], 12), 10)
            energy.unlink()
            self.assertIsNone(meter.power([domain], 14))
            energy.write_text("20000000")
            self.assertIsNone(meter.power([domain], 16))

    def test_process_list_omits_exited_llama_servers(self):
        with TemporaryDirectory() as temp, patch("telemetry.PROC", Path(temp)):
            for pid, state in ((10, "S (sleeping)"), (11, "Z (zombie)")):
                process = Path(temp) / str(pid)
                process.mkdir()
                (process / "comm").write_text("llama-server\n")
                (process / "status").write_text(f"State:\t{state}\nVmRSS:\t1024 kB\n")
                (process / "cmdline").write_bytes(b"llama-server\0--model\0/tmp/demo.gguf\0")
            self.assertEqual(llama_processes(), [{"pid": 10, "model": "demo.gguf", "rss": 1024 ** 2}])

    def test_sampled_power_accepts_fresh_values_and_rejects_stale_or_invalid(self):
        with TemporaryDirectory() as temp:
            sample = Path(temp) / "power.json"
            with patch("telemetry.RAPL_SAMPLE", sample):
                self.assertEqual(sampled_power(100), {})
                sample.write_text('{"monotonic": 95, "cpu": 24.5, "dram": 3.1}')
                self.assertEqual(sampled_power(100), {"cpu": 24.5, "dram": 3.1})
                self.assertEqual(sampled_power(106), {})
                sample.write_text('{"monotonic": 95, "cpu": -1, "dram": true}')
                self.assertEqual(sampled_power(100), {})

    def test_runner_validates_and_applies_vulkan_presets(self):
        with TemporaryDirectory() as temp:
            library = Path(temp)
            ornith = library / ORNITH_Q5
            other = library / "other.gguf"
            ornith.write_bytes(b"data")
            other.write_bytes(b"data")
            help_ok = SimpleNamespace(stdout=b"--moe-cache-mib N\n--slot-save-path PATH\n--ui, --webui\n")
            with patch("server.subprocess.run", return_value=help_ok):
                runner = Runner("/bin/true", 0, [library])
            self.assertTrue(runner.preset_supported)
            self.assertTrue(runner.slot_actions_supported)
            with self.assertRaises(ValueError):
                runner.start({"model": str(ornith), "preset": "unknown"})
            with self.assertRaises(ValueError):
                runner.start({"model": str(other), "preset": "ornith-q5-16k"})
            proc = SimpleNamespace(pid=42, poll=lambda: None, stdout=Mock(readline=lambda _: b""), terminate=Mock(), wait=Mock())
            with patch("server.subprocess.Popen", return_value=proc) as popen, patch("server.Thread"):
                runner.start({"model": str(ornith), "preset": "ornith-q5-64k"})
            cmd = popen.call_args.args[0]
            self.assertIn("--moe-cache-mib", cmd)
            self.assertEqual(cmd[cmd.index("--moe-cache-mib") + 1], "2080")
            self.assertEqual(cmd[cmd.index("--ctx-size") + 1], "65536")
            self.assertIn("--slot-save-path", cmd)
            runner.close()

    def test_runner_qwen4_64k_preset_with_dflash2_and_internal_key(self):
        with TemporaryDirectory() as temp:
            library = Path(temp)
            qwen4 = library / QWEN4_Q4
            draft = library / QWEN4_DFLASH_Q4
            qwen4.write_bytes(b"data")
            draft.write_bytes(b"draft")
            help_ok = SimpleNamespace(
                stdout=b"--moe-cache-mib N\n--slot-save-path PATH\n--api-key-file F\n--ui, --webui\n--metrics\n--slots\n--kv-unified\n"
            )
            with patch("server.subprocess.run", return_value=help_ok):
                runner = Runner("/bin/true", 0, [library], lock_loopback=True)
            proc = SimpleNamespace(pid=99, poll=lambda: None, stdout=Mock(readline=lambda _: b""), terminate=Mock(), wait=Mock())
            with patch("server.subprocess.Popen", return_value=proc) as popen, patch("server.Thread"):
                runner.start({"model": str(qwen4), "preset": "qwen4-64k"})
            cmd = popen.call_args.args[0]
            self.assertIn("--moe-cache-mib", cmd)
            self.assertEqual(cmd[cmd.index("--moe-cache-mib") + 1], "992")
            self.assertEqual(cmd[cmd.index("--ctx-size") + 1], "65536")
            self.assertIn("-md", cmd)
            self.assertEqual(cmd[cmd.index("-md") + 1], str(draft))
            self.assertIn("--ui", cmd)
            self.assertIn("--slot-save-path", cmd)
            self.assertIn("--api-key-file", cmd)
            self.assertTrue(runner.internal_headers().get("Authorization", "").startswith("Bearer "))
            runner.close()

    def test_keystore_hot_reload_rotation_and_cookie_invalidation(self):
        with TemporaryDirectory() as temp:
            key_file = Path(temp) / "api.key"
            key_file.write_text("# comment\nsk-initial-123456\n", encoding="utf-8")
            store = KeyStore(key_file)
            self.assertTrue(store.verify("sk-initial-123456"))
            self.assertFalse(store.verify("wrong"))
            old_cookie = f"local_llm_auth={store.cookie_token()}"
            self.assertTrue(store.verify_cookie(old_cookie))

            new_key = store.generate()
            self.assertTrue(new_key.startswith("sk-llm-"))
            self.assertTrue(store.verify(new_key))
            self.assertFalse(store.verify("sk-initial-123456"))
            self.assertFalse(store.verify_cookie(old_cookie))
            self.assertTrue(store.verify_cookie(f"local_llm_auth={store.cookie_token()}"))
            self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)

    def test_slots_snapshot_and_erase_guards_busy_slot(self):
        with TemporaryDirectory() as temp:
            help_ok = SimpleNamespace(stdout=b"--slot-save-path PATH\n")
            with patch("server.subprocess.run", return_value=help_ok):
                runner = Runner("/bin/true", 8791, [Path(temp)])
            runner.state = "ready"
            runner.model = "Qwen4"
            slots_payload = b'[{"id":0,"n_ctx":65536,"n_prompt_tokens":32768,"is_processing":false,"speculative":true,"id_task":7},{"id":1,"n_ctx":65536,"n_prompt_tokens":1000,"is_processing":true,"id_task":8}]'
            props_payload = b'{"model_alias":"qwen4-35b-a3b"}'

            def fake_req(method, path, timeout=1.5):
                if method == "GET" and path == "/slots":
                    return 200, slots_payload
                if method == "GET" and path == "/props":
                    return 200, props_payload
                if method == "POST" and path == "/slots/0?action=erase":
                    return 200, b'{"id_slot":0,"n_erased":32768}'
                return 404, b"{}"

            with patch.object(runner, "_upstream_request", side_effect=fake_req):
                snap = runner.slots_snapshot()
                self.assertTrue(snap["available"])
                self.assertEqual(snap["total_slots"], 2)
                self.assertEqual(snap["active_slots"], 1)
                self.assertEqual(snap["used_tokens"], 33768)
                self.assertEqual(snap["model"], "qwen4-35b-a3b")

                erased = runner.erase_slot(0)
                self.assertEqual(erased, {"id_slot": 0, "n_erased": 32768})
                with self.assertRaises(RuntimeError):
                    runner.erase_slot(1)
                with self.assertRaises(LookupError):
                    runner.erase_slot(99)

    def test_prometheus_metrics_parser(self):
        sample = """
# HELP llamacpp:prompt_tokens_seconds Average prompt throughput
llamacpp:prompt_tokens_seconds 61.17
llamacpp:predicted_tokens_seconds 20.67
llamacpp:kv_cache_usage_ratio 0.5
"""
        parsed = parse_prometheus_metrics(sample)
        self.assertAlmostEqual(parsed["prompt_tps"], 61.17)
        self.assertAlmostEqual(parsed["predicted_tps"], 20.67)
        self.assertAlmostEqual(parsed["kv_cache_usage_ratio"], 0.5)


if __name__ == "__main__":
    unittest.main()
