"""Settings from the environment (deploy/.env)."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://dates:dates@localhost:5432/dates"
    dates_key: str = ""
    trusted_proxy: str = "192.168.0.70"
    # Lets the API run without Caddy in front (local dev and tests only)
    dev_user: str = ""

    # The AI hub gateway: the Ollama API plus Whisper, with one queue for the GPU
    ollama_url: str = "http://ai-hub:11434"
    llm_model: str = "gemma4:e4b"
    embed_model: str = "nomic-embed-text"
    # "ollama" (the AI hub) or "openrouter" (text only; screenshots and video frames still need the hub)
    llm_provider: str = "ollama"
    openrouter_api_key: str = ""
    openrouter_model: str = "nvidia/nemotron-3.5-lightning:free"

    ha_url: str = "http://192.168.0.108:8123"
    ha_token: str = ""
    notify_targets: str = ""

    ticketmaster_key: str = ""
    google_places_key: str = ""  # photos of places from Google Places (New); empty turns it off
    google_save_hero: bool = True  # keep the photos of a Google search on disk (the first is the hero of an item with none)
    google_photo_daily_cap: int = 30  # image downloads a day (the only billed request)
    google_photo_monthly_cap: int = 900  # and a month; Google gives 1,000 free
    google_photo_auto: bool = True  # fetch photos every morning for listings that have no picture
    google_photo_auto_daily_cap: int = 20  # the morning run stops here and leaves the rest for the button

    photon_url: str = "http://photon:2322"
    osrm_car_url: str = "http://osrm-car:5000"
    osrm_foot_url: str = "http://osrm-foot:5000"
    searxng_url: str = "http://searxng:8080"
    # Playwright run-server for pages that need a real browser; empty turns the feature off
    browser_url: str = ""

    data_dir: Path = Path("/data")
    # Built SvelteKit app (copied in by deploy/Dockerfile.app)
    static_dir: Path = Path("/app/static")
    default_tz: str = "America/Los_Angeles"


@lru_cache
def get_settings() -> Settings:
    return Settings()
