import os
import tempfile
import unittest
from pathlib import Path

try:
    from gemini_client import GeminiClient
except ModuleNotFoundError:
    GeminiClient = None


class GeminiClientExistenceTests(unittest.TestCase):
    def test_client_class_exists(self):
        self.assertIsNotNone(GeminiClient, "GeminiClient should be defined")


class GeminiClientEnvTests(unittest.TestCase):
    def setUp(self):
        if GeminiClient is None:
            self.skipTest("GeminiClient not implemented yet")

    def test_missing_api_key_raises(self):
        os.environ.pop("GEMINI_API_KEY", None)
        with self.assertRaises(ValueError):
            GeminiClient.from_env()

    def test_from_env_loads_dotenv_and_model_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("GEMINI_API_KEY=env-test-key\n")
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GEMINI_MODEL", None)

            client = GeminiClient.from_env(dotenv_path=str(env_path))
            self.assertEqual(client.api_key, "env-test-key")
            self.assertTrue(client.model)


class _FakeProvider:
    def __init__(self):
        self.calls = []

    def generate(self, system_prompt, user_prompt, max_output_tokens, temperature):
        self.calls.append((system_prompt, user_prompt, max_output_tokens, temperature))
        return "ok"


class GeminiClientGenerateTests(unittest.TestCase):
    def setUp(self):
        if GeminiClient is None:
            self.skipTest("GeminiClient not implemented yet")

    def test_generate_calls_provider(self):
        provider = _FakeProvider()
        client = GeminiClient(api_key="test", model="test-model", provider=provider)
        text = client.generate("sys", "user")
        self.assertEqual(text, "ok")
        self.assertEqual(provider.calls[0][0], "sys")
        self.assertEqual(provider.calls[0][1], "user")


class _StubSdkProvider:
    last_instance = None

    def __init__(self, api_key, model):
        self.api_key = api_key
        self.model = model
        self.calls = []
        _StubSdkProvider.last_instance = self

    def generate(self, system_prompt, user_prompt, max_output_tokens, temperature):
        self.calls.append((system_prompt, user_prompt, max_output_tokens, temperature))
        return "ok"


class GeminiClientDefaultProviderTests(unittest.TestCase):
    def setUp(self):
        if GeminiClient is None:
            self.skipTest("GeminiClient not implemented yet")

    def test_generate_uses_default_provider(self):
        import gemini_client as module

        original = getattr(module, "_GeminiSdkProvider", None)
        try:
            module._GeminiSdkProvider = _StubSdkProvider
            _StubSdkProvider.last_instance = None
            client = module.GeminiClient(api_key="k", model="m")
            text = client.generate("sys", "user")
            self.assertEqual(text, "ok")
            self.assertIsNotNone(_StubSdkProvider.last_instance)
            self.assertEqual(_StubSdkProvider.last_instance.calls[0][0], "sys")
        finally:
            if original is not None:
                module._GeminiSdkProvider = original


if __name__ == "__main__":
    unittest.main()
