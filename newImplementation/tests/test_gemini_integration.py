import os
import sys
from pathlib import Path


NEW_IMPL_DIR = Path(__file__).resolve().parents[1]
if str(NEW_IMPL_DIR) not in sys.path:
    sys.path.insert(0, str(NEW_IMPL_DIR))

import main as main_module
from agent import MigrationAgent


def test_parser_uses_gemini_api_env_for_default_api_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key")
    parser = main_module.build_parser()
    args = parser.parse_args(["translate", "--input", "/tmp/query.sql"])
    assert args.api_key == "gemini-test-key"
    assert args.safety_mode == "strict"


def test_parser_accepts_explicit_safety_mode():
    parser = main_module.build_parser()
    args = parser.parse_args(["migrate", "--input", "/tmp/file.vb", "--safety-mode", "aggressive"])
    assert args.safety_mode == "aggressive"


def test_agent_constructs_gemini_provider_with_api_key(monkeypatch):
    captured = {}

    class StubProvider:
        def __init__(self, api_key, model):
            captured["api_key"] = api_key
            captured["model"] = model

        def generate(self, system_prompt, user_prompt, max_output_tokens, temperature):
            captured["system_prompt"] = system_prompt
            captured["user_prompt"] = user_prompt
            return "SELECT 1"

    import agent as agent_module

    monkeypatch.setattr(agent_module, "_GeminiSdkProvider", StubProvider)

    agent = MigrationAgent(api_key="gemini-live-key", model="gemini-2.5-pro")
    out = agent._llm_call("sys", "user", max_tokens=123)

    assert out == "SELECT 1"
    assert captured["api_key"] == "gemini-live-key"
    assert captured["model"] == "gemini-2.5-pro"
