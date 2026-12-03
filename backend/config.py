"""Application configuration loaded from environment / .env.

All settings flow through this module so the rest of the codebase doesn't
have to read os.environ directly. Tests can override with monkeypatch on
the module attributes.
"""
from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


# Workspace root = parent of the backend/ directory.
BACKEND_DIR = Path(__file__).resolve().parent
WORKSPACE_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(WORKSPACE_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Chat provider (OpenAI-compatible; Gemini API or OpenRouter) ---
    # The names say OpenRouter for historical reasons; production points
    # OPENROUTER_BASE_URL at the Gemini API.
    openrouter_api_key: str = ""
    # Comma-separated model ids. Only read once, to seed the chat_models
    # table on first boot; after that the list is edited on /admin.
    openrouter_models: str = ""
    # Deprecated single-model setting, used only when OPENROUTER_MODELS is
    # empty so older .env files keep working.
    openrouter_model: str = "google/gemma-4-26b-a4b-it:free"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # --- Turnstile ---
    turnstile_sitekey: str = "2x00000000000000000000AA"  # Always fail by default
    turnstile_secret: str = "2x0000000000000000000000000000000AA"
    turnstile_dev_bypass: bool = False  # NEVER true in production

    # --- Deploy webhook ---
    deploy_webhook_secret: str = ""
    # Only pushes to this branch deploy; other refs and events are skipped.
    deploy_branch: str = "master"
    # systemd unit name to restart on deploy. Empty string disables restart.
    deploy_systemd_unit: str = "backend"
    # Where the deploy handler writes the "please restart" trigger. The
    # matching systemd .path unit (deploy/backend-restart.path) watches for
    # this file appearing, and deploy/backend-restart.conf (tmpfiles.d)
    # creates the parent directory group-writable on every boot — the app
    # process (typically www-data) must be able to create the trigger, and
    # /run itself is root-owned 0755 so it cannot.
    deploy_restart_flag: str = "/run/backend-restart/trigger"

    # --- ntfy notifications ---
    # Set NTFY_ENABLED=1 to send. Disabled by default so dev never spams you.
    ntfy_enabled: bool = False
    ntfy_base_url: str = ""        # e.g. https://ntfy.yourdomain.com (no trailing /)
    ntfy_topic: str = ""           # single topic, e.g. "lukas-portfolio"
    ntfy_auth_token: str = ""      # optional Bearer token

    # --- Admin ---
    # /admin signs in through Authelia (OIDC, authorization code + PKCE) and
    # lets in members of ADMIN_OIDC_GROUP only. All four of issuer, client
    # id, client secret and session secret must be set, or sign-in answers
    # 503. The redirect URI registered in Authelia is BASE_URL + /admin/callback.
    admin_oidc_issuer: str = ""          # e.g. https://login.gruenzweil.cc (no trailing /)
    admin_oidc_client_id: str = ""
    admin_oidc_client_secret: str = ""
    admin_oidc_group: str = "admins"
    # Signs the session cookie. Any long random string; changing it signs
    # everyone out.
    admin_session_secret: str = ""
    admin_session_hours: int = 12
    admin_dev_bypass: bool = False  # NEVER true in production
    admin_dev_user: str = "lukas@local"

    # --- Database ---
    database_path: str = str(WORKSPACE_ROOT / "resume.db")

    # --- Paths ---
    site_dir: str = str(WORKSPACE_ROOT / "site")
    content_dir: str = str(WORKSPACE_ROOT / "content")
    templates_dir: str = str(BACKEND_DIR / "templates")
    static_generated_dir: str = str(WORKSPACE_ROOT / "static" / "generated")
    files_dir: str = str(WORKSPACE_ROOT / "site" / "files")
    secure_files_dir: str = str(WORKSPACE_ROOT / "site" / "files" / "secure")

    # --- Public-facing URLs (for generating absolute links in admin responses) ---
    # Used to construct full share URLs for secure links, OG tags, etc.
    # Should be the public origin (no trailing slash), e.g. https://lukasgruenzweil.com
    base_url: str = "http://localhost:8000"

    # --- Client IP ---
    # Peers allowed to set CF-Connecting-IP (comma-separated IPs or CIDR
    # ranges). In production: the cloudflared host as uvicorn sees it.
    # Empty = trust nobody, so every IP is the TCP peer.
    trusted_proxy_ips: str = ""

    # --- App ---
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "info"

    # --- Rate limits (slowapi format) ---
    chat_rate_limit: str = "10/minute"
    feedback_rate_limit: str = "5/minute"
    track_rate_limit: str = "120/minute"
    deploy_rate_limit: str = "10/minute"

    # --- Live homelab status (GET /api/status) ---
    # Number of homelab nodes shown in the footer and on the main page. Static on purpose:
    # the page never queries Proxmox, so no internal hosts leak.
    homelab_nodes: int = 4
    # How long the per-project "last push" dates from the GitHub API stay
    # cached. Unauthenticated GitHub allows 60 requests/hour per IP.
    github_cache_seconds: int = 3600
    # Read-only token (fine-grained, public repositories, no permissions) for
    # the GraphQL API behind the profile README images (backend/readme/).
    # Empty: the images are drawn with sample numbers.
    github_token: str = ""

    # --- Chat safety ---
    chat_max_tokens: int = 600
    chat_max_history_messages: int = 20
    chat_request_timeout_seconds: float = 30.0
    # Longest user message accepted, in characters. Longer messages are
    # rejected before they reach the model (and before they land in the
    # history that is resent on every later turn). Recruiter questions are
    # a sentence or two; 1000 chars leaves plenty of room.
    chat_max_message_chars: int = 1000
    # How long a model that answered 429, is overloaded or unreachable is
    # skipped by later requests, in seconds. Free-tier quotas are per minute.
    chat_model_cooldown_seconds: float = 60.0
    # Cooldown for a model the provider says doesn't exist (404): a retired
    # model won't come back in a minute.
    chat_model_unavailable_cooldown_seconds: float = 3600.0
    # Upper bound for one chat request across all model attempts. Timeouts
    # fall through to the next model, so without it a request could take
    # len(models) x CHAT_REQUEST_TIMEOUT_SECONDS.
    chat_total_timeout_seconds: float = 60.0

    # --- Privacy ---
    # Chat logs, feedback, analytics events and secure-link access logs
    # older than this are deleted (at startup, then daily).
    data_retention_days: int = 90

    @property
    def chat_models(self) -> list[str]:
        """OPENROUTER_MODELS (or the legacy OPENROUTER_MODEL), deduplicated, in order."""
        models = [m.strip() for m in self.openrouter_models.split(",")]
        models = list(dict.fromkeys(m for m in models if m))
        return models or [self.openrouter_model]


settings = Settings()
