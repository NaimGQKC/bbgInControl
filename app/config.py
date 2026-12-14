"""All configuration comes from environment variables (never hardcode Meta IDs, tokens or numbers)."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # General
    base_url: str = "http://localhost:8000"  # public URL (used for OAuth redirects)
    database_url: str = "sqlite:///./sparrow.db"
    timezone: str = "Europe/Madrid"
    admin_user: str = "admin"
    admin_password: str = "change-me"
    session_secret: str = "change-me-too"
    contact_email: str = ""  # shown on the privacy / data deletion pages
    public_whatsapp: str = ""  # Sparrow's public WhatsApp number (digits with country code, e.g. 34600123456): contact links and the downloadable contact card
    # Shown on the legal pages (a Spanish provider must publish them). Override with LEGAL_ENTITY / LEGAL_NIF / LEGAL_ADDRESS.
    legal_entity: str = ""  # set LEGAL_ENTITY in Railway (never in the repo)
    legal_nif: str = ""  # LEGAL_NIF
    legal_address: str = ""  # LEGAL_ADDRESS
    assistant_name: str = "Lucía"  # the named (and openly AI) guide agents talk to during onboarding
    ops_whatsapp: str = ""  # your own mobile: gets a WhatsApp when an agent presses "necesito ayuda"
    # Fernet key used to encrypt per-agent tokens in the DB (python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())")
    encryption_key: str = ""

    # Modes: "live" talks to the real APIs, "fake" keeps everything in memory (tests / local demo)
    whatsapp_mode: str = "live"
    calendar_mode: str = "live"
    llm_mode: str = "live"

    # Meta / WhatsApp Cloud API
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_config_id: str = ""  # Embedded Signup configuration id (Facebook Login for Business)
    meta_verify_token: str = "sparrow-verify"  # the string you type in the webhook settings
    graph_version: str = "v23.0"
    # Dev / pilot fallback: the test number (used when an account has no Meta integration yet)
    wa_phone_number_id: str = ""
    wa_waba_id: str = ""
    wa_token: str = ""
    # The Sparrow number: sends "needs you" alerts to agents
    sparrow_phone_number_id: str = ""
    sparrow_wa_token: str = ""
    sparrow_waba_id: str = ""
    # The shared number for agents who let Sparrow manage everything (flow B): owners are messaged from it, never from the agent's own phone.
    # Kept apart from the Sparrow alert number above so a quality problem from cold messages never silences the alerts.
    managed_enabled: bool = False
    managed_phone_number_id: str = ""
    managed_wa_token: str = ""
    managed_waba_id: str = ""
    managed_brand_name: str = "Sparrow AI"  # the name owners see: an AI-native agency that works with local agents (set the real one in Railway)
    managed_lead_price_eur: int = 50  # the default price when a lead has no asking price (per-agent override: settings["lead_price"])
    managed_price_rate: float = 0.0017  # price per accepted lead = this share of the asking price (0.17%) ...
    managed_price_floor_eur: int = 50  # ... never below this ...
    managed_price_round_eur: int = 10  # ... rounded to the nearest multiple of this (founder PRD, 14 Dec 2026). No cap.
    managed_promo_leads: int = 0  # a new agent's first leads cost the pilot price...
    managed_promo_price_eur: int = 30  # ...then the zone's own rate (settings["zone_prices"] of the pool), else managed_lead_price_eur
    managed_auto_approve: bool = False  # False: a new agent from /alta waits for the operator's OK before receiving any lead
    pilot_meta_rate_eur: float = 0.0585  # estimated Meta cost of one delivered marketing template in Spain (national pilot spend cap)
    pilot_casafari_lead_rate_eur: float = 0.20  # estimated CASAFARI cost per lead found (the PRD range was 0.08 to 0.27)
    pilot_optout_max_rate: float = 0.05  # the pilot stops itself above this share of opt-outs ...
    pilot_optout_window: int = 50  # ... among the last this many contacted owners ...
    pilot_optout_min_sample: int = 20  # ... once at least this many have been contacted
    managed_offer_hours: int = 24  # a lead nobody accepts in this time is reported to the operator
    default_flow: str = "b"  # "b" = new agents start in the short Sparrow-managed sign-up (/alta, the core flow); "a" = the agent's own number (chat onboarding)
    run_worker_in_web: bool = True  # one web app runs both the web server and the job worker
    template_language: str = "es"

    # Pricing (shown in the onboarding chat) and Stripe. No STRIPE_PAYMENT_LINK = the payment step is skipped (free pilots).
    integration_fee_eur: int = 0  # one-time, per agent (0 = no setup fee; the payment step is skipped without STRIPE_PAYMENT_LINK)
    meeting_fee_eur: int = 30  # per booked meeting
    stripe_payment_link: str = ""  # a Stripe Payment Link (https://buy.stripe.com/...)
    stripe_webhook_secret: str = ""  # whsec_... of the webhook that sends checkout.session.completed to /webhooks/stripe

    # Google Calendar
    google_client_id: str = ""
    google_client_secret: str = ""

    # The AI model. "azure_openai" (covered by Microsoft for Startups credits), "openai" or "anthropic"
    llm_provider: str = "azure_openai"
    azure_openai_llm_deployment: str = "gpt-5.4"  # the deployment name you chose in Azure AI Foundry
    llm_reasoning_effort: str = "low"  # for GPT-5 family models: low = fast replies. Empty for gpt-4o/4.1
    openai_model: str = "gpt-5.4"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5"

    # OpenAI key: used for the AI when LLM_PROVIDER=openai, and for voice notes (optional: without it the AI asks the lead to write)
    openai_api_key: str = ""
    # ...or Azure OpenAI (covered by Microsoft for Startups credits): a whisper / gpt-4o-transcribe deployment
    azure_openai_endpoint: str = ""  # https://<resource>.openai.azure.com
    azure_openai_key: str = ""
    azure_transcribe_deployment: str = ""

    # Caps on AI usage, so nobody can burn the token budget (see engine._ai_over_limit)
    ai_max_turns_per_lead_day: int = 20  # AI replies to one lead in 24 h; beyond it the chat goes to the agent
    ai_max_turns_per_lead_week: int = 60  # same, over 7 days
    ai_max_turns_per_account_day: int = 400  # all leads of one agent in 24 h (circuit breaker)
    ai_max_help_turns: int = 40  # messages to the onboarding help chat per agent (screenshots included)
    ai_max_user_chars: int = 1000  # longer lead messages are cut before they reach the model
    llm_max_output_tokens: int = 1200  # per model call (includes the model's hidden reasoning)

    # Prospecting: private-seller listings from CASAFARI (app/prospecting.py). Off unless both the global switch
    # and the account's settings["prospecting"]["enabled"] are on.
    prospecting_enabled: bool = False  # global kill switch
    casafari_mode: str = "fake"  # live | fake
    casafari_api_key: str = ""
    prospecting_max_pages_per_run: int = 4  # pages per ZONE per run (25 listings, 10 tokens each); hard-capped at 4 (the Free plan's depth)
    prospecting_run_hour: int = 9  # local hour of the daily pull for each enabled account (not before; the next allowed time if it is later)
    prospecting_daily_token_budget: int = 100  # CASAFARI tokens one account may spend per local day (10 tokens = EUR 0.40); a run stops when it is used up
    prospecting_global_daily_token_budget: int = 300  # CASAFARI tokens ALL accounts together may spend per local day (a second cap above the per-account one)
    prospecting_send_interval_seconds: int = 90  # first messages of one run leave this far apart (never a burst from the agent's own number)
    casafari_min_interval_seconds: int = 11  # the Free plan allows 6 searches a minute
    prospecting_retention_days: int = 365  # a never-answered CASAFARI lead is deleted after this
    casafari_closed_on: str = ""  # YYYY-MM-DD the CASAFARI account closed: their data must go within 30 days

    # Timing (seconds)
    first_message_delay: int = 30
    reply_delay: int = 30
    reply_max_delay: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
