import io
import json
import os
import tempfile
import unittest
from unittest import mock

import ai
import app
import doctor
import local_config


class AiProviderTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.config_path = os.path.join(self.folder.name, "config.json")
        self.config_path_patch = mock.patch.object(local_config, "PATH", self.config_path)
        self.config_path_patch.start()
        self.addCleanup(self.config_path_patch.stop)
        self.usage_patch = mock.patch.object(ai, "USAGE_PATH", os.path.join(self.folder.name, "usage.jsonl"))
        self.usage_patch.start()
        self.addCleanup(self.usage_patch.stop)

    def save(self, config):
        with open(self.config_path, "w", encoding="utf-8") as stream:
            json.dump(config, stream)

    def current(self):
        return local_config.read()

    def test_first_run_creates_defaults_and_existing_settings_are_preserved(self):
        self.assertTrue(local_config.ensure())
        defaults = local_config.read()
        self.assertEqual(defaults["model"], "deepseek-flash")
        self.assertNotIn("provider", defaults)  # Existing configs stay migration-free.
        self.save({"api_key": "keep-me", "model": "legacy-model", "future_option": {"x": 1}})
        local_config.ensure()
        loaded = local_config.read()
        self.assertEqual(loaded["api_key"], "keep-me")
        self.assertEqual(loaded["model"], "legacy-model")
        self.assertEqual(loaded["future_option"], {"x": 1})

    def test_malformed_json_has_actionable_error_and_load_falls_back(self):
        with open(self.config_path, "w", encoding="utf-8") as stream:
            stream.write("{bad json")
        with self.assertRaisesRegex(ValueError, "JSON 格式有误"):
            local_config.read()
        self.assertEqual(local_config.load()["model"], "deepseek-flash")
        self.assertFalse(ai.cloud_allowed())
        with self.assertRaisesRegex(ValueError, "JSON 格式有误"):
            app._update_config({"privacy": "strict"})
        with open(self.config_path, encoding="utf-8") as stream:
            self.assertEqual(stream.read(), "{bad json")

    def test_bom_config_retains_unknown_fields_and_key_after_path_edit(self):
        stored = {"api_key": "old-key", "future_option": {"x": 1}, "model": "custom-version"}
        with open(self.config_path, "w", encoding="utf-8-sig") as stream:
            json.dump(stored, stream)
        app._update_config({"ensp_path": self.folder.name})
        cfg = self.current()
        self.assertEqual(cfg["ensp_path"], self.folder.name)
        for name, value in stored.items():
            self.assertEqual(cfg[name], value)

    def test_local_mode_blocks_both_chat_transports_even_with_a_saved_key(self):
        self.save({"cloud_enabled": False, "api_key": "retained-test-value"})
        messages = [{"role": "user", "content": "test"}]
        with mock.patch.object(ai.urllib.request, "urlopen") as request:
            self.assertIn("本地规则模式", ai.chat(messages)["error"])
            with self.assertRaisesRegex(RuntimeError, "本地规则模式"):
                list(ai.chat_stream(messages))
            request.assert_not_called()
        self.assertTrue(ai.ready())

    def test_provider_error_response_is_not_echoed_to_ui_or_usage_file(self):
        self.save({"provider": "qwen", "api_keys": {"qwen": "sample-key"}})
        error = ai.urllib.error.HTTPError("https://example.test", 401, "invalid", {},
                                         io.BytesIO(b'Invalid Authorization: Bearer sample-key'))
        with mock.patch.object(ai.urllib.request, "urlopen", side_effect=error):
            result = ai.chat([{"role": "user", "content": "test"}])
        self.assertIn("通义千问", result["error"])
        self.assertIn("401", result["error"])
        self.assertNotIn("sample-key", result["error"])
        with open(ai.USAGE_PATH, encoding="utf-8") as stream:
            self.assertNotIn("sample-key", stream.read())

    def test_legacy_endpoint_detects_provider_without_migrating_config(self):
        self.save({"api_key": "deepseek-secret", "base_url": "https://api.deepseek.com/v1/chat/completions",
                   "model": "legacy-model", "temperature": 0.2, "calibration": [10, 20]})
        cfg = ai.load_config()
        self.assertEqual(cfg["provider"], "deepseek")
        self.assertEqual(cfg["model"], "legacy-model")
        self.assertEqual(cfg["api_key"], "deepseek-secret")
        self.assertEqual(self.current()["calibration"], [10, 20])

    def test_explicit_provider_never_uses_an_unscoped_legacy_key(self):
        self.save({"provider": "qwen", "api_key": "possibly-another-provider-key",
                   "base_url": local_config.PROVIDERS["qwen"]["base_url"], "model": "qwen-plus"})
        self.assertFalse(ai.ready())

    def test_deepseek_environment_key_does_not_cross_provider_switch(self):
        self.save({"api_key": "legacy-deepseek", "base_url": "https://api.deepseek.com",
                   "model": "deepseek-flash"})
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "environment-deepseek"}):
            changes = app._ai_changes({"provider": "qwen", "model": "qwen-plus"})
            app._update_config(changes)
            cfg = ai.load_config()
            self.assertEqual(cfg["provider"], "qwen")
            self.assertEqual(cfg["base_url"], local_config.PROVIDERS["qwen"]["base_url"])
            self.assertEqual(cfg["api_key"], "")
            self.assertEqual(self.current()["api_keys"]["deepseek"], "legacy-deepseek")

            app._update_config(app._ai_changes({"provider": "qwen", "model": "qwen-plus",
                                                "api_key": "qwen-secret"}))
            self.assertEqual(ai.load_config()["api_key"], "qwen-secret")
            app._update_config(app._ai_changes({"provider": "openai", "model": "gpt-4.1-mini"}))
            self.assertEqual(ai.load_config()["provider"], "openai")
            self.assertEqual(ai.load_config()["api_key"], "")
            self.assertNotIn("qwen-secret", json.dumps(ai.status()))

            app._update_config(app._ai_changes({"provider": "qwen", "model": "qwen-plus"}))
            self.assertEqual(ai.load_config()["api_key"], "qwen-secret")

    def test_saving_legacy_config_migrates_its_key_to_its_own_provider_slot(self):
        self.save({"api_key": "legacy-qwen-secret", "base_url": local_config.PROVIDERS["qwen"]["base_url"],
                   "model": "qwen-turbo"})
        changes = app._ai_changes({"provider": "qwen", "model": "qwen-turbo"})
        app._update_config(changes)
        self.assertEqual(ai.load_config()["api_key"], "legacy-qwen-secret")
        self.assertEqual(self.current()["api_keys"]["qwen"], "legacy-qwen-secret")

    def test_custom_endpoint_change_gets_a_distinct_key_slot(self):
        self.save({"provider": "openai", "base_url": local_config.PROVIDERS["openai"]["base_url"],
                   "model": "gpt-4.1-mini", "api_keys": {"openai": "openai-secret"}})
        endpoint1 = "https://gateway.example/v1"
        app._update_config(app._ai_changes({"provider": "custom", "base_url": endpoint1,
                                            "model": "model-a", "api_key": "gateway-a-secret"}))
        self.assertEqual(ai.load_config()["api_key"], "gateway-a-secret")
        app._update_config(app._ai_changes({"provider": "custom", "base_url": "https://other.example/v1",
                                            "model": "model-b"}))
        self.assertEqual(ai.load_config()["api_key"], "")

    def test_ai_chat_uses_selected_provider_and_openai_compatible_body(self):
        self.save({"provider": "openai", "api_keys": {"openai": "openai-secret"}, "model": "gpt-4.1-mini",
                   "base_url": local_config.PROVIDERS["openai"]["base_url"], "temperature": 0.4})
        response = io.BytesIO(json.dumps({"choices": [{"message": {"content": "hello"},
                                                       "finish_reason": "stop"}]}).encode())
        with mock.patch.object(ai.urllib.request, "urlopen", return_value=response) as urlopen:
            result = ai.chat([{"role": "user", "content": "test"}], thinking=True)
        self.assertTrue(result["ok"])
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer openai-secret")
        body = json.loads(request.data.decode())
        self.assertEqual(body["model"], "gpt-4.1-mini")
        self.assertNotIn("thinking", body)

    def test_chat_endpoint_does_not_duplicate_full_completion_suffix(self):
        for value in ("https://gateway.example/v1", "https://gateway.example/v1/chat/completions"):
            with self.subTest(value=value):
                self.assertEqual(ai._chat_endpoint(value), "https://gateway.example/v1/chat/completions")

    def test_streaming_uses_selected_endpoint_and_decodes_sse(self):
        self.save({"provider": "zhipu", "api_keys": {"zhipu": "glm-secret"}, "model": "glm-5.4",
                   "base_url": local_config.PROVIDERS["zhipu"]["base_url"]})
        lines = [
            b'data: {"choices":[{"delta":{"content":"hello"}}]}\n',
            b"data: [DONE]\n",
        ]
        response = mock.MagicMock()
        response.__enter__.return_value = iter(lines)
        with mock.patch.object(ai.urllib.request, "urlopen", return_value=response) as urlopen:
            self.assertEqual(list(ai.chat_stream([{"role": "user", "content": "test"}])), ["hello"])
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://open.bigmodel.cn/api/paas/v4/chat/completions")
        body = json.loads(request.data.decode())
        self.assertEqual(body["model"], "glm-5.4")

    def test_status_exposes_public_provider_metadata_but_never_key(self):
        self.save({"provider": "qwen", "api_keys": {"qwen": "super-secret"}, "model": "qwen-plus",
                   "base_url": local_config.PROVIDERS["qwen"]["base_url"]})
        status = ai.status()
        self.assertTrue(status["configured"])
        self.assertEqual(status["providerLabel"], "阿里云百炼 / 通义千问")
        self.assertEqual(status["providers"][-1]["id"], "custom")
        self.assertNotIn("api_key", status)
        self.assertNotIn("super-secret", json.dumps(status))

    def test_invalid_custom_endpoint_and_provider_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "接口地址必须"):
            app._ai_changes({"provider": "custom", "base_url": "file:///tmp/model", "model": "m"})
        with self.assertRaisesRegex(ValueError, "服务商选项无效"):
            app._ai_changes({"provider": "unknown"})
        with self.assertRaisesRegex(ValueError, "查询参数"):
            app._ai_changes({"provider": "custom", "base_url": "https://example.test/v1?token=secret",
                             "model": "m"})


class InstallationPathTests(unittest.TestCase):
    def test_directories_executables_and_quoted_paths_are_supported(self):
        with tempfile.TemporaryDirectory() as folder:
            ensp_exe = os.path.join(folder, "eNSP_Client.exe")
            vbox_exe = os.path.join(folder, "VBoxManage.exe")
            for path in (ensp_exe, vbox_exe):
                with open(path, "wb") as stream:
                    stream.write(b"test")
            self.assertEqual(doctor.installation_path(folder, "eNSP_Client.exe"), folder)
            self.assertEqual(doctor.installation_path(f'"{ensp_exe}"', "eNSP_Client.exe"), folder)
            self.assertEqual(doctor.installation_path(folder, "VBoxManage.exe"), vbox_exe)

    def test_invalid_configured_path_falls_back_to_detected_installation(self):
        with tempfile.TemporaryDirectory() as folder:
            exe = os.path.join(folder, "eNSP_Client.exe")
            with open(exe, "wb") as stream:
                stream.write(b"test")
            with mock.patch.object(doctor, "ENSP_HINTS", [folder]):
                self.assertEqual(doctor.find_ensp({"ensp_path": "Q:/not-installed"}), folder)


if __name__ == "__main__":
    unittest.main()
