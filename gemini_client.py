import os

try:
    from dotenv import load_dotenv
except Exception:
    load_dotenv = None


class _GeminiSdkProvider:
    def __init__(self, api_key: str, model: str):
        try:
            from google import genai
        except Exception as exc:
            raise RuntimeError(
                "google-genai is required. Install it with `pip install google-genai`."
            ) from exc

        self._genai = genai
        self._client = genai.Client(api_key=api_key)
        self._model = model

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int,
        temperature: float,
    ) -> str:
        config = None
        if hasattr(self._genai, "types"):
            config = self._genai.types.GenerateContentConfig(
                system_instruction=system_prompt,
                max_output_tokens=max_output_tokens,
                temperature=temperature,
            )

        response = self._client.models.generate_content(
            model=self._model,
            contents=user_prompt,
            config=config,
        )
        return getattr(response, "text", str(response))


class GeminiClient:
    def __init__(self, api_key: str, model: str = "gemini-1.5-pro", provider=None):
        self.api_key = api_key
        self.model = model
        self._provider = provider

    @classmethod
    def from_env(cls, dotenv_path: str | None = None):
        if load_dotenv is not None:
            load_dotenv(dotenv_path)
        elif dotenv_path and os.path.exists(dotenv_path):
            with open(dotenv_path) as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key, value)

        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required")
        model = os.environ.get("GEMINI_MODEL") or "gemini-1.5-pro"
        return cls(api_key=api_key, model=model)

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int = 16000,
        temperature: float = 0.2,
    ) -> str:
        if self._provider is None:
            self._provider = _GeminiSdkProvider(self.api_key, self.model)
        return self._provider.generate(system_prompt, user_prompt, max_output_tokens, temperature)
