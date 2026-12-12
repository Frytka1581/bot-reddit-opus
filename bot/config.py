# -*- coding: utf-8 -*-
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from dotenv import load_dotenv


def _as_bool(value: Optional[str], default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class NicheConfig:
    name: str
    weight: float = 0.25
    subreddits: List[str] = field(default_factory=list)


@dataclass
class MonetizationConfig:
    target_duration_min: float = 62.0
    target_duration_max: float = 78.0
    enable_series_part2: bool = True
    series_probability: float = 0.25
    cta_overlay_text: str = "Who was wrong? Comment below!"
    pinned_comment_cta_suffix: str = ""
    midroll_widget_enabled: bool = True
    midroll_widget_start_sec: float = 15.0
    midroll_widget_duration_sec: float = 3.5
    midroll_widget_text: str = "Please like & follow to support me — it means a lot!"
    description_support_text: str = "Please like & subscribe to support me, it means a lot!"


@dataclass
class ContentConfig:
    format: str = "reddit"  # "reddit" lub "chat"
    chat_theme: str = "light"  # "light" lub "dark"
    mode: str = "hybrid"
    gemini_model: str = "gemini-3.5-flash"
    min_reddit_score: int = 150
    reddit_timeframe: str = "week"
    max_story_words: int = 225
    min_story_words: int = 190


@dataclass
class AudioConfig:
    provider: str = "edge"
    male_voices: List[str] = field(
        default_factory=lambda: [
            "en-US-ChristopherNeural",
            "en-US-GuyNeural",
            "en-US-RogerNeural",
            "en-GB-RyanNeural",
        ]
    )
    female_voices: List[str] = field(
        default_factory=lambda: [
            "en-US-AriaNeural",
            "en-GB-SoniaNeural",
            "en-US-MichelleNeural",
        ]
    )
    rate: str = "+22%"
    chat_rate: str = "+32%"
    slow_retry_rate: str = "+12%"
    pitch_male: str = "-3Hz"
    pitch_female: str = "+4Hz"
    voice_punch: bool = True
    music_volume: float = 0.14
    enable_hook_sfx: bool = True
    hook_sfx_volume: float = 0.35
    loudnorm: bool = True


@dataclass
class VideoConfig:
    width: int = 1080
    height: int = 1920
    fps: int = 30
    crf: int = 23
    preset: str = "veryfast"
    threads: int = 2
    subtitle_engine: str = "auto"
    subtitle_max_words_per_chunk: int = 3
    subtitle_max_chars_per_chunk: int = 22
    background_dirs: List[str] = field(default_factory=lambda: ["assets/backgrounds", ".", "tlo"])
    chat_background_dirs: List[str] = field(default_factory=lambda: ["assets/chat_backgrounds"])
    music_dir: str = "assets/music"
    enable_progress_bar: bool = True
    card_style: str = "modern"
    card_template: str = "reddit_temp.png"
    allow_hflip_variation: bool = True
    allow_color_variation: bool = True
    vignette: bool = True
    bg_speed_min: float = 1.5
    bg_speed_max: float = 2.0
    bg_scene_cuts: int = 4
    hide_subtitles_during_card: bool = True


@dataclass
class RPiConfig:
    min_free_disk_mb: int = 1500
    max_cpu_temp_c: float = 78.0
    use_nice: bool = True
    nice_level: int = 10
    keep_uploaded_days: int = 7
    max_output_dir_mb: int = 2048


@dataclass
class PathsConfig:
    data_dir: Path
    output_dir: Path
    uploaded_dir: Path
    temp_dir: Path
    logs_dir: Path
    db_path: Path


@dataclass
class YouTubeConfig:
    enabled: bool = False
    privacy_status: str = "public"
    category_id: str = "24"
    post_pinned_comment: bool = True
    client_secrets_file: str = "client_secrets.json"
    token_file: str = "token.json"
    legacy_pickle_file: str = "token.pickle"


@dataclass
class InstagramConfig:
    enabled: bool = False
    share_to_feed: bool = True
    post_first_comment: bool = True
    graph_api_version: str = "v21.0"
    staging_mode: str = "r2"
    tunnel_staging_dir: str = "data/staging_public"
    delete_staging_after_publish: bool = True
    ig_user_id: str = ""
    ig_access_token: str = ""
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = ""
    r2_public_base_url: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = "auto"
    public_base_url: str = ""


@dataclass
class TikTokConfig:
    enabled: bool = False
    publish_mode: str = "inbox"
    privacy_level: str = "PUBLIC_TO_EVERYONE"
    disable_duet: bool = False
    disable_stitch: bool = False
    disable_comment: bool = False
    token_file: str = "data/tiktok_token.json"
    client_key: str = ""
    client_secret: str = ""
    access_token: str = ""
    refresh_token: str = ""


@dataclass
class WebhookConfig:
    enabled: bool = False
    send_multipart_file: bool = True
    url: str = ""
    token: str = ""


@dataclass
class TelegramConfig:
    enabled: bool = False
    send_video_on_draft: bool = True
    notify_on_success: bool = True
    notify_on_error: bool = True
    bot_token: str = ""
    chat_id: str = ""


@dataclass
class ZernioConfig:
    enabled: bool = False
    api_key: str = ""
    publish_now: bool = True
    tiktok_draft: bool = False
    tiktok_privacy_level: str = "PUBLIC_TO_EVERYONE"
    tiktok_allow_comment: bool = True
    tiktok_allow_duet: bool = True
    tiktok_allow_stitch: bool = True
    instagram_share_to_feed: bool = True
    instagram_post_first_comment: bool = True
    target_platforms: List[str] = field(default_factory=lambda: ["instagram", "tiktok"])
    account_ids: List[str] = field(default_factory=list)


@dataclass
class PlatformsConfig:
    youtube: YouTubeConfig = field(default_factory=YouTubeConfig)
    instagram: InstagramConfig = field(default_factory=InstagramConfig)
    tiktok: TikTokConfig = field(default_factory=TikTokConfig)
    webhook: WebhookConfig = field(default_factory=WebhookConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    zernio: ZernioConfig = field(default_factory=ZernioConfig)


@dataclass
class BotConfig:
    root_dir: Path
    gemini_api_key: str
    elevenlabs_api_key: str
    elevenlabs_voice_id: str
    openai_api_key: str
    monetization: MonetizationConfig
    niches: List[NicheConfig]
    content: ContentConfig
    audio: AudioConfig
    video: VideoConfig
    rpi: RPiConfig
    paths: PathsConfig
    platforms: PlatformsConfig
    env_sources: List[str] = field(default_factory=list)

    def resolve_path(self, p: str | Path) -> Path:
        path = Path(p)
        if path.is_absolute():
            return path
        return (self.root_dir / path).resolve()

    def ensure_dirs(self) -> None:
        for d in (
            self.paths.data_dir,
            self.paths.output_dir,
            self.paths.uploaded_dir,
            self.paths.temp_dir,
            self.paths.logs_dir,
            self.paths.db_path.parent,
            self.resolve_path(self.platforms.instagram.tunnel_staging_dir),
            self.resolve_path(self.video.music_dir),
        ):
            d.mkdir(parents=True, exist_ok=True)


def _filter_dict(cls, data: Dict[str, Any]) -> Dict[str, Any]:
    allowed = set(cls.__dataclass_fields__.keys())
    return {k: v for k, v in (data or {}).items() if k in allowed}


def load_config(config_path: str | Path | None = None, env_path: str | Path | None = None) -> BotConfig:
    root = Path(config_path).resolve().parent if config_path else Path(__file__).resolve().parent.parent
    cfg_file = Path(config_path).resolve() if config_path else (root / "config.yaml")

    env_sources: List[str] = []
    if env_path is not None:
        explicit_env = Path(env_path).resolve()
        if explicit_env.exists():
            load_dotenv(explicit_env, override=False)
            env_sources.append(explicit_env.name)
    else:
        for candidate_name in ("klucze.env", ".env"):
            candidate = root / candidate_name
            if candidate.exists():
                load_dotenv(candidate, override=False)
                env_sources.append(candidate_name)

    raw: Dict[str, Any] = {}
    if cfg_file.exists():
        with open(cfg_file, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

    monetization = MonetizationConfig(**_filter_dict(MonetizationConfig, raw.get("monetization", {})))
    niches = [NicheConfig(**_filter_dict(NicheConfig, n)) for n in raw.get("niches", [])]
    if not niches:
        niches = [
            NicheConfig(name="drama_aita", weight=0.4, subreddits=["AmItheAsshole", "TrueOffMyChest"]),
            NicheConfig(name="revenge", weight=0.35, subreddits=["pettyrevenge", "ProRevenge"]),
            NicheConfig(name="finance_career", weight=0.25, subreddits=["antiwork", "personalfinance"]),
        ]

    content = ContentConfig(**_filter_dict(ContentConfig, raw.get("content", {})))
    audio = AudioConfig(**_filter_dict(AudioConfig, raw.get("audio", {})))
    video = VideoConfig(**_filter_dict(VideoConfig, raw.get("video", {})))
    rpi = RPiConfig(**_filter_dict(RPiConfig, raw.get("rpi", {})))

    raw_paths = raw.get("paths", {})
    paths = PathsConfig(
        data_dir=(root / raw_paths.get("data_dir", "data")).resolve(),
        output_dir=(root / raw_paths.get("output_dir", "output")).resolve(),
        uploaded_dir=(root / raw_paths.get("uploaded_dir", "uploaded")).resolve(),
        temp_dir=(root / raw_paths.get("temp_dir", "data/tmp")).resolve(),
        logs_dir=(root / raw_paths.get("logs_dir", "logs")).resolve(),
        db_path=(root / raw_paths.get("db_path", "data/bot.db")).resolve(),
    )

    raw_plat = raw.get("platforms", {})
    yt_raw = _filter_dict(YouTubeConfig, raw_plat.get("youtube", {}))
    yt_cfg = YouTubeConfig(**yt_raw)
    yt_cfg.enabled = _as_bool(os.getenv("YOUTUBE_ENABLED"), yt_cfg.enabled)
    if os.getenv("YOUTUBE_CLIENT_SECRETS_FILE"):
        yt_cfg.client_secrets_file = os.getenv("YOUTUBE_CLIENT_SECRETS_FILE", yt_cfg.client_secrets_file).strip()

    ig_raw = _filter_dict(InstagramConfig, raw_plat.get("instagram", {}))
    ig_cfg = InstagramConfig(**ig_raw)
    ig_cfg.enabled = _as_bool(os.getenv("INSTAGRAM_ENABLED"), ig_cfg.enabled)
    ig_cfg.ig_user_id = os.getenv("IG_USER_ID", ig_cfg.ig_user_id)
    ig_cfg.ig_access_token = os.getenv("IG_ACCESS_TOKEN", ig_cfg.ig_access_token)
    ig_cfg.r2_account_id = os.getenv("R2_ACCOUNT_ID", ig_cfg.r2_account_id)
    ig_cfg.r2_access_key_id = os.getenv("R2_ACCESS_KEY_ID", ig_cfg.r2_access_key_id)
    ig_cfg.r2_secret_access_key = os.getenv("R2_SECRET_ACCESS_KEY", ig_cfg.r2_secret_access_key)
    ig_cfg.r2_bucket = os.getenv("R2_BUCKET", ig_cfg.r2_bucket)
    ig_cfg.r2_public_base_url = os.getenv("R2_PUBLIC_BASE_URL", ig_cfg.r2_public_base_url)
    ig_cfg.s3_endpoint_url = os.getenv("S3_ENDPOINT_URL", ig_cfg.s3_endpoint_url)
    ig_cfg.s3_region = os.getenv("S3_REGION", ig_cfg.s3_region)
    ig_cfg.public_base_url = os.getenv("PUBLIC_BASE_URL", ig_cfg.public_base_url)

    tt_raw = _filter_dict(TikTokConfig, raw_plat.get("tiktok", {}))
    tt_cfg = TikTokConfig(**tt_raw)
    tt_cfg.enabled = _as_bool(os.getenv("TIKTOK_ENABLED"), tt_cfg.enabled)
    tt_cfg.client_key = os.getenv("TIKTOK_CLIENT_KEY", tt_cfg.client_key)
    tt_cfg.client_secret = os.getenv("TIKTOK_CLIENT_SECRET", tt_cfg.client_secret)
    tt_cfg.access_token = os.getenv("TIKTOK_ACCESS_TOKEN", tt_cfg.access_token)
    tt_cfg.refresh_token = os.getenv("TIKTOK_REFRESH_TOKEN", tt_cfg.refresh_token)
    if os.getenv("TIKTOK_PUBLISH_MODE"):
        tt_cfg.publish_mode = os.getenv("TIKTOK_PUBLISH_MODE", tt_cfg.publish_mode).strip()

    wh_raw = _filter_dict(WebhookConfig, raw_plat.get("webhook", {}))
    wh_cfg = WebhookConfig(**wh_raw)
    wh_cfg.enabled = _as_bool(os.getenv("WEBHOOK_ENABLED"), wh_cfg.enabled)
    wh_cfg.url = os.getenv("PUBLISH_WEBHOOK_URL", wh_cfg.url)
    wh_cfg.token = os.getenv("PUBLISH_WEBHOOK_TOKEN", wh_cfg.token)

    tg_raw = _filter_dict(TelegramConfig, raw_plat.get("telegram", {}))
    tg_cfg = TelegramConfig(**tg_raw)
    tg_cfg.enabled = _as_bool(os.getenv("TELEGRAM_ENABLED"), tg_cfg.enabled)
    tg_cfg.bot_token = os.getenv("TELEGRAM_BOT_TOKEN", tg_cfg.bot_token)
    tg_cfg.chat_id = os.getenv("TELEGRAM_CHAT_ID", tg_cfg.chat_id)

    zn_raw = _filter_dict(ZernioConfig, raw_plat.get("zernio", {}))
    zn_cfg = ZernioConfig(**zn_raw)
    zn_cfg.enabled = _as_bool(os.getenv("ZERNIO_ENABLED"), zn_cfg.enabled)
    zn_cfg.api_key = os.getenv("ZERNIO_API_KEY", zn_cfg.api_key)
    zn_cfg.publish_now = _as_bool(os.getenv("ZERNIO_PUBLISH_NOW"), zn_cfg.publish_now)
    zn_cfg.tiktok_draft = _as_bool(os.getenv("ZERNIO_TIKTOK_DRAFT"), zn_cfg.tiktok_draft)
    if os.getenv("ZERNIO_TARGET_PLATFORMS"):
        zn_cfg.target_platforms = [
            p.strip().lower()
            for p in os.getenv("ZERNIO_TARGET_PLATFORMS", "").split(",")
            if p.strip()
        ]

    cfg = BotConfig(
        root_dir=root,
        gemini_api_key=os.getenv("GEMINI_API_KEY", ""),
        elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY", ""),
        elevenlabs_voice_id=os.getenv("ELEVENLABS_VOICE_ID", ""),
        openai_api_key=os.getenv("OPENAI_API_KEY", ""),
        monetization=monetization,
        niches=niches,
        content=content,
        audio=audio,
        video=video,
        rpi=rpi,
        paths=paths,
        platforms=PlatformsConfig(
            youtube=yt_cfg,
            instagram=ig_cfg,
            tiktok=tt_cfg,
            webhook=wh_cfg,
            telegram=tg_cfg,
            zernio=zn_cfg,
        ),
        env_sources=env_sources,
    )
    return cfg
