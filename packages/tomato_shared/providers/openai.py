import httpx

from tomato_shared.providers.openai_compatible import OpenAICompatibleProvider


class OpenAIProvider(OpenAICompatibleProvider):
    name = "openai"
    disabled_by_default = True

    def __init__(self, api_key: str | None, base_url: str, model: str, client: httpx.AsyncClient):
        super().__init__(api_key, base_url, model, client)
