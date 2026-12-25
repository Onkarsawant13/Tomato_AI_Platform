import httpx

from tomato_shared.providers.base import ChatProvider
from tomato_shared.providers.gemini import GeminiProvider
from tomato_shared.providers.groq import GroqProvider
from tomato_shared.settings import Settings, get_settings


class ProviderRegistry:
    def __init__(self) -> None:
        self.client: httpx.AsyncClient | None = None
        self.providers: dict[str, ChatProvider] = {}
        self.prices: dict[str, tuple[float | None, float | None]] = {}
        self.reference_price_sources: dict[str, str] = {}

    async def open(self, settings: Settings | None = None) -> None:
        settings = settings or get_settings()
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
        self.providers = {
            "gemini": GeminiProvider(
                settings.gemini_api_key,
                settings.gemini_base_url,
                settings.gemini_model,
                self.client,
            ),
            "groq": GroqProvider(
                settings.groq_api_key,
                settings.groq_base_url,
                settings.groq_model,
                self.client,
            ),
        }
        self.prices = {
            "gemini": (
                settings.gemini_input_reference_price_per_million_usd,
                settings.gemini_output_reference_price_per_million_usd,
            ),
            "groq": (
                settings.groq_input_reference_price_per_million_usd,
                settings.groq_output_reference_price_per_million_usd,
            ),
        }
        self.reference_price_sources = {
            "gemini": (
                "https://aistudio.google.com/docs/models/gemini-3.5-flash-lite "
                f"(checked {settings.reference_price_as_of})"
            ),
            "groq": (
                "https://console.groq.com/docs/model/openai/gpt-oss-20b "
                f"(checked {settings.reference_price_as_of})"
            ),
        }

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    def configured(self) -> list[ChatProvider]:
        return [
            provider
            for provider in self.providers.values()
            if provider.api_key and provider.model
        ]

    def order_by_configured_cost(
        self,
        candidates: list[ChatProvider],
    ) -> list[ChatProvider]:
        def cost(provider: ChatProvider) -> tuple[float, str]:
            input_price, output_price = self.prices.get(provider.name, (None, None))
            if input_price is None or output_price is None:
                return float("inf"), provider.name
            return input_price + output_price, provider.name

        return sorted(candidates, key=cost)
