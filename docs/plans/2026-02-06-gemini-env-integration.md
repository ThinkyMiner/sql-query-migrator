# Gemini API + .env Integration Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Replace Anthropic usage with Gemini, load API credentials from `.env`, and add a dedicated Gemini client module.

**Architecture:** Add `gemini_client.py` as a thin wrapper around the official Gemini SDK, including `.env` loading helpers. Update `agent.py` to use the new client while keeping the pipeline unchanged. Update `run_example.py` to read `GEMINI_API_KEY`/`GEMINI_MODEL` from `.env` (with optional CLI override). Add minimal unit tests for the client and env loading.

**Tech Stack:** Python 3, `google-genai`, `python-dotenv`, `unittest` (stdlib)

### Task 1: Add failing tests for Gemini client existence + env key requirement

**Files:**
- Create: `tests/test_gemini_client.py`

**Step 1: Write the failing test**

```python
import os
import unittest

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


if __name__ == "__main__":
    unittest.main()
```

**Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests.test_gemini_client -v`
Expected: FAIL because `GeminiClient` is `None`.

**Step 3: Write minimal implementation**

Implement `gemini_client.py` with a `GeminiClient` class and a `from_env()` classmethod that raises if `GEMINI_API_KEY` is missing.

**Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests.test_gemini_client -v`
Expected: PASS for existence + missing key test.

**Step 5: Commit**

Skip (no git repo).

### Task 2: Add failing test for `.env` loading and model default

**Files:**
- Modify: `tests/test_gemini_client.py`

**Step 1: Write the failing test**

```python
import tempfile
from pathlib import Path

# ... existing imports/tests ...

class GeminiClientEnvTests(unittest.TestCase):
    # ... existing setUp ...

    def test_from_env_loads_dotenv_and_model_default(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("GEMINI_API_KEY=env-test-key\n")
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("GEMINI_MODEL", None)

            client = GeminiClient.from_env(dotenv_path=str(env_path))
            self.assertEqual(client.api_key, "env-test-key")
            self.assertTrue(client.model)
```

**Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests.test_gemini_client -v`
Expected: FAIL because `.env` loading/default model aren’t implemented.

**Step 3: Write minimal implementation**

Add `.env` loading (via `python-dotenv`) and a default model fallback in `GeminiClient.from_env`.

**Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests.test_gemini_client -v`
Expected: PASS.

**Step 5: Commit**

Skip (no git repo).

### Task 3: Add failing test for provider injection + generate call

**Files:**
- Modify: `tests/test_gemini_client.py`

**Step 1: Write the failing test**

```python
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
```

**Step 2: Run test to verify it fails**

Run: `python3 -m unittest tests.test_gemini_client -v`
Expected: FAIL because provider injection/generate not implemented.

**Step 3: Write minimal implementation**

Add provider injection and `generate()` in `GeminiClient` to delegate to provider.

**Step 4: Run test to verify it passes**

Run: `python3 -m unittest tests.test_gemini_client -v`
Expected: PASS.

**Step 5: Commit**

Skip (no git repo).

### Task 4: Implement real Gemini provider using official SDK

**Files:**
- Modify: `gemini_client.py`

**Step 1: Write the failing test**

No new tests (covered by provider injection). This step is wiring the real SDK provider.

**Step 2: Implement minimal SDK provider**

Add a private provider class that uses `google-genai` and supports system + user prompts, `max_output_tokens`, and `temperature`. Keep SDK import lazy so tests don’t require the package.

**Step 3: Run tests**

Run: `python3 -m unittest tests.test_gemini_client -v`
Expected: PASS.

**Step 4: Commit**

Skip (no git repo).

### Task 5: Update pipeline to use Gemini + .env

**Files:**
- Modify: `agent.py`
- Modify: `run_example.py`
- Create: `requirements.txt`
- Create: `.env.example`

**Step 1: Update `agent.py`**

Replace Anthropic with `GeminiClient` and pass `system_prompt`/`user_prompt` to `GeminiClient.generate`. Keep behavior and JSON extraction unchanged.

**Step 2: Update `run_example.py`**

Load `.env` at startup, read `GEMINI_API_KEY`/`GEMINI_MODEL` (optional CLI override), and instantiate `OracleToPgAgent` with Gemini config.

**Step 3: Add requirements + env example**

Add `google-genai` and `python-dotenv` to `requirements.txt`, along with existing dependencies like `sqlparse`.
Add `.env.example` with `GEMINI_API_KEY=...` and `GEMINI_MODEL=...`.

**Step 4: Run tests**

Run: `python3 -m unittest tests.test_gemini_client -v`
Expected: PASS.

**Step 5: Commit**

Skip (no git repo).
