from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import Any


class ApiType(StrEnum):
    GOOGLE = "google"
    OPENAI = "openai"
    OPENAI_IMAGES = "openai_images"


class APIErrorType(Enum):
    INVALID_ARGUMENT = "invalid_argument"
    AUTH_FAILED = "auth_failed"
    QUOTA_EXHAUSTED = "quota_exhausted"
    NOT_FOUND = "not_found"
    RATE_LIMIT = "rate_limit"
    SERVER_ERROR = "server_error"
    TRANSIENT_ERROR = "transient_error"  # 瞬态错误，可重试但不冷却Key
    SAFETY_BLOCK = "safety_block"
    DEBUG_INFO = "debug_info"
    UNKNOWN = "unknown"


@dataclass
class PluginError(Exception):
    error_type: APIErrorType
    message: str
    status_code: int | None = None
    raw_data: dict[str, Any] | None = None

    def __str__(self):
        return f"[{self.error_type.name}] {self.message}"


@dataclass
class ConnectionPreset:
    name: str
    api_type: ApiType
    api_base: str
    model: str
    stream: bool | None = None
    api_keys: list[str] = field(default_factory=list)
    extra_config: dict[str, Any] = field(default_factory=dict)


@dataclass
class GenerationConfig:
    prompt: str
    negative_prompt: str | None = None
    image_size: str = "1K"  # --r
    aspect_ratio: str = "default"  # --ar
    steps: int = 20
    timeout: int = 300  # --to
    enable_search: bool = False  # --s
    enable_thinking: bool = False  # --t
    upscale_instruction: str | None = None  # --up
    extra_params: dict[str, Any] = field(default_factory=dict)


@dataclass
class ApiRequest:
    api_key: str
    preset: ConnectionPreset
    gen_config: GenerationConfig
    image_bytes_list: list[bytes] = field(default_factory=list)

    proxy_url: str | None = None
    debug_mode: bool = False


@dataclass
class GenResult:
    images: list[bytes]
    text_content: str | None = None
    model_name: str = ""
    cost_time: float = 0.0
    finish_reason: str = "success"
    actual_cost: int = 0
    enhancer_model: str | None = None
    enhancer_instruction: str | None = None
    connection_preset: ConnectionPreset | None = None
    storage_warning: bool = False


@dataclass
class UserQuota:
    user_id: str
    remaining: int
    used_today: int = 0
    last_checkin: str = ""
