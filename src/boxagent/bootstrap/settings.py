"""Read environment configuration only at the composition boundary."""

import math
import os
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Self

from boxagent.core.paths import RESOURCE_ROOT as ROOT
from boxagent.infrastructure.memory.system_one import ARK_BASE_URL


@dataclass(frozen=True)
class Settings:
    root: Path
    data_dir: Path
    log_dir: Path
    codex_home: Path
    builtin_skills_dir: Path
    user_skills_dir: Path
    default_pet: Path
    voice_model: str
    qwen_history_character_budget: int
    codex_history_character_budget: int
    qwen_checkpoint_trigger_characters: int
    checkpoint_source_character_limit: int
    qwen_api_key: str
    qwen_transport: str
    qwen_workspace_id: str
    qwen_region: str
    aoq_sdk_dir: Path
    aoq_work_dir: Path
    task_provider: str
    task_model: str
    deepseek_model: str
    deepseek_base_url: str
    deepseek_api_key: str
    jev_mem_python: Path
    jev_mem_cache: Path
    jev_mem_backend: str
    typesafe_api_key: str
    decision_provider: str
    decision_api_key: str
    decision_base_url: str
    decision_model: str
    perception_python: Path
    perception_model: Path
    soul_file: Path
    engine_watch: bool
    memory_session_consolidation_enabled: bool = True
    memory_consolidation_idle_seconds: float = 30.0
    memory_consolidation_min_turns: int = 2
    intent_reference_enabled: bool = True
    qwen_websocket_proxy: str = "auto"
    aoq_output_device: str = ""
    web_search_enabled: bool = True
    wechat_enabled: bool = False
    wechat_notify_all: bool = False
    game_companion_enabled: bool = False
    wuwa_cloud_vision_enabled: bool = False
    wuwa_scene_vision_enabled: bool = False
    vision_bundle: Path | None = None

    @property
    def runs_dir(self) -> Path:
        """Legacy task-run root independent from process logs."""
        return self.data_dir / "runs"

    @property
    def uses_unified_sessions(self) -> bool:
        """Rollback takes precedence, including installs with no legacy source."""
        root = self.data_dir / "sessions"
        return not (root / ".rollback-v1").exists() and (
            (root / ".migrated-v1").exists()
            or not (self.data_dir / "conversations/index.json").exists())

    def task_run_dir(self, task_id: str, *, now: datetime | None = None) -> Path:
        moment = now or datetime.now().astimezone()
        return (self.runs_dir / moment.strftime("%Y-%m-%d")
                / f"{moment.strftime('%H%M%S')}-{task_id}")

    def with_log_dir(self, path: str | Path) -> Self:
        return replace(self, log_dir=Path(path).expanduser().resolve())


def read_optional_setting(name: str) -> str:
    if value := os.environ.get(name):
        return value
    if os.environ.get('BOXAGENT_PACKAGED') == '1':
        return ''
    path = ROOT / ".env.local"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def read_optional_secret(name: str) -> str:
    return read_optional_setting(name)


def read_secret(name: str, message: str) -> str:
    if value := read_optional_secret(name):
        return value
    raise RuntimeError(message)


def resolve_soul_file(data_dir: str | Path | None = None) -> Path:
    if configured := os.environ.get("BOXAGENT_SOUL_FILE"):
        return Path(configured).expanduser().resolve()
    local = Path(data_dir or ROOT / ".runtime/pet") / "SOUL.md"
    if local.is_file():
        return local
    return ROOT / "assets/personas/default/SOUL.md"


def read_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"", "0", "false", "no", "off"}


def read_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    value = int(raw) if raw is not None else default
    if value <= 0:
        raise ValueError(f"{name} 必须大于 0")
    return value


def read_positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    value = float(raw) if raw is not None else default
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} 必须为正有限数")
    return value


def read_renamed_setting(current: str, legacy: str, default: str | Path) -> str:
    """Read the canonical setting while accepting one migration alias."""
    return os.environ.get(current, os.environ.get(legacy, str(default)))


def resolve_jev_mem_cache(data_dir: str | Path) -> Path:
    configured = read_renamed_setting(
        "BOXAGENT_JEV_MEM_CACHE", "BOXAGENT_JEV_MEMORY_CACHE", "")
    if configured:
        return Path(configured).expanduser().resolve()
    current = Path(data_dir) / "memory/jev-mem"
    legacy = Path(data_dir) / "memory/jev"
    # Existing installations keep using their current Store without silently
    # splitting long-term memory across two directories. New installs use the
    # explicit Jev-Mem name.
    return legacy if legacy.exists() and not current.exists() else current


DECISION_PROVIDERS = ("auto", "aliyun", "typesafe", "volcengine")


def resolve_decision_model(
    *,
    provider: str | None,
    dashscope_key: str,
    workspace_id: str,
    region: str,
    typesafe_key: str,
    ark_key: str = "",
) -> tuple[str, str, str, str]:
    """Choose the System One decision service shared by memory and intent.

    Aliyun Model Studio hosts the same System One protocol under the
    workspace endpoint, reachable from mainland China; TypeSafe.ai's public API
    rejects some regions (HTTP 451). ``auto`` prefers Aliyun when its workspace
    is configured, because the realtime voice already depends on it.
    """
    provider = (provider or "auto").strip().lower()
    if provider not in DECISION_PROVIDERS:
        raise ValueError("BOXAGENT_DECISION_PROVIDER 只支持 auto、aliyun、typesafe 或 volcengine")
    if provider == "auto":
        provider = "aliyun" if dashscope_key and workspace_id else "typesafe"
    if provider == "volcengine":
        return (provider, ark_key, ARK_BASE_URL,
                read_optional_setting("BOXAGENT_ARK_MODEL") or "doubao-seed-2-1-lite-260915")
    if provider == "aliyun":
        base_url = (f"https://{workspace_id}.{region}.maas.aliyuncs.com/compatible-mode"
                    if workspace_id else "")
        return (provider, dashscope_key, base_url,
                read_optional_setting("BOXAGENT_DECISION_MODEL") or "decision-model")
    return (provider, typesafe_key,
            read_optional_setting("TYPESAFE_BASE_URL") or "https://api.typesafe.ai",
            read_optional_setting("TYPESAFE_DEFAULT_MODEL") or "jev-latest")


def load_settings(*, log_dir: str | Path | None = None) -> Settings:
    default_data = (
        Path.home() / "Library/Application Support/BoxAgent"
        if os.environ.get("BOXAGENT_PACKAGED") == "1"
        else ROOT / ".runtime/pet"
    )
    data = Path(os.environ.get("BOXAGENT_DATA_DIR", default_data)).expanduser().resolve()
    configured_log = Path(log_dir).expanduser().resolve() if log_dir else data / "logs"
    runtime = data / 'runtimes' if os.environ.get('BOXAGENT_PACKAGED') == '1' else ROOT / '.runtime'
    qwen_api_key = read_optional_secret("DASHSCOPE_API_KEY")
    qwen_workspace_id = read_optional_setting("BOXAGENT_DASHSCOPE_WORKSPACE_ID").strip()
    qwen_region = (read_optional_setting("BOXAGENT_DASHSCOPE_REGION") or "cn-beijing").strip()
    typesafe_api_key = read_optional_secret("TYPESAFE_API_KEY")
    vision_bundle = read_optional_setting("BOXAGENT_WUWA_COREML_BUNDLE").strip()
    decision = resolve_decision_model(
        provider=read_optional_setting("BOXAGENT_DECISION_PROVIDER"),
        dashscope_key=qwen_api_key, workspace_id=qwen_workspace_id,
        region=qwen_region, typesafe_key=typesafe_api_key,
        ark_key=read_optional_secret("ARK_API_KEY"))
    return Settings(
        root=ROOT,
        data_dir=data,
        log_dir=configured_log,
        codex_home=Path(read_optional_setting("BOXAGENT_CODEX_HOME")
                        or data / "runtimes/codex-home").expanduser().resolve(),
        builtin_skills_dir=ROOT / "skills/builtin",
        user_skills_dir=Path(os.environ.get(
            "BOXAGENT_SKILLS_DIR", data / "skills")).expanduser().resolve(),
        default_pet=ROOT / "assets/vrm/models/zome",
        voice_model=os.environ.get(
            "BOXAGENT_VOICE_MODEL", "qwen3.8-omni-flash-realtime"),
        qwen_history_character_budget=read_positive_int(
            "BOXAGENT_QWEN_HISTORY_CHARS", 24000),
        codex_history_character_budget=read_positive_int(
            "BOXAGENT_CODEX_HISTORY_CHARS", 24000),
        qwen_checkpoint_trigger_characters=read_positive_int(
            "BOXAGENT_QWEN_CHECKPOINT_TRIGGER_CHARS", 18000),
        checkpoint_source_character_limit=read_positive_int(
            "BOXAGENT_CHECKPOINT_SOURCE_CHARS", 32000),
        qwen_api_key=qwen_api_key,
        qwen_transport=(read_optional_setting("BOXAGENT_QWEN_TRANSPORT")
                        or "auto").strip().lower(),
        qwen_websocket_proxy=(read_optional_setting("BOXAGENT_QWEN_WEBSOCKET_PROXY")
                              or "auto").strip().lower(),
        aoq_output_device=os.environ.get(
            "BOXAGENT_AOQ_OUTPUT_DEVICE", read_optional_setting("BOXAGENT_AOQ_OUTPUT_DEVICE")
        ).strip(),
        qwen_workspace_id=qwen_workspace_id,
        qwen_region=qwen_region,
        aoq_sdk_dir=Path(read_optional_setting("BOXAGENT_AOQ_SDK_DIR")
                         or runtime / "aoq-sdk/1.3.0/frameworks").expanduser().resolve(),
        aoq_work_dir=Path(read_optional_setting("BOXAGENT_AOQ_WORK_DIR")
                          or data / "runtimes/aoq").expanduser().resolve(),
        task_provider=read_optional_setting("BOXAGENT_TASK_PROVIDER") or "deepseek",
        task_model=read_optional_setting("BOXAGENT_TASK_MODEL") or "gpt-5.6-luna",
        deepseek_model=os.environ.get("BOXAGENT_DEEPSEEK_MODEL", "deepseek-flash"),
        deepseek_base_url=os.environ.get("BOXAGENT_DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        deepseek_api_key=read_optional_secret("DEEPSEEK_API_KEY"),
        memory_session_consolidation_enabled=read_bool(
            "BOXAGENT_MEMORY_SESSION_CONSOLIDATION", True),
        memory_consolidation_idle_seconds=read_positive_float(
            "BOXAGENT_MEMORY_CONSOLIDATION_IDLE_SECONDS", 30.0),
        memory_consolidation_min_turns=read_positive_int(
            "BOXAGENT_MEMORY_CONSOLIDATION_MIN_TURNS", 2),
        web_search_enabled=read_bool("BOXAGENT_WEB_SEARCH_ENABLED", True),
        jev_mem_python=Path(
            read_renamed_setting(
                "BOXAGENT_JEV_MEM_PYTHON",
                "BOXAGENT_JEV_MEMORY_PYTHON",
                runtime
                / (
                    "jev-mem-venv/Scripts/python.exe"
                    if os.name == "nt"
                    else "jev-mem-venv/bin/python"
                ),
            )
        ),
        jev_mem_cache=resolve_jev_mem_cache(data),
        jev_mem_backend=read_renamed_setting(
            "BOXAGENT_JEV_MEM_BACKEND", "BOXAGENT_JEV_MEMORY_BACKEND", "auto"),
        typesafe_api_key=typesafe_api_key,
        decision_provider=decision[0],
        decision_api_key=decision[1],
        decision_base_url=decision[2],
        decision_model=decision[3],
        perception_python=Path(
            read_optional_setting("BOXAGENT_PERCEPTION_PYTHON")
            or runtime
            / ("vision-venv/Scripts/python.exe" if os.name == "nt" else "vision-venv/bin/python")
        )
        .expanduser()
        .absolute(),
        perception_model=Path(
            read_optional_setting("BOXAGENT_PERCEPTION_MODEL")
            or runtime / ("models/qwen3.5-0.8b" if os.name == "nt" else "models/qwen3.5-0.8b-mlx")
        )
        .expanduser()
        .resolve(),
        soul_file=resolve_soul_file(data),
        engine_watch=read_bool("BOXAGENT_ENGINE_WATCH", default=(ROOT / ".git").exists()),
        intent_reference_enabled=(read_optional_setting("BOXAGENT_INTENT_REFERENCE") or "1")
        .strip()
        .lower()
        not in {"0", "false", "no", "off"},
        wechat_enabled=(read_optional_setting("BOXAGENT_WECHAT_ENABLED") or "0").strip().lower()
                       not in {"0", "false", "no", "off"},
        wechat_notify_all=read_bool("BOXAGENT_WECHAT_NOTIFY_ALL", default=False),
        game_companion_enabled=(read_optional_setting("BOXAGENT_GAME_COMPANION") or "0")
        .strip()
        .lower()
        not in {"0", "false", "no", "off"},
        wuwa_cloud_vision_enabled=(read_optional_setting("BOXAGENT_WUWA_CLOUD_VISION") or "0")
        .strip()
        .lower()
        not in {"0", "false", "no", "off"},
        wuwa_scene_vision_enabled=(read_optional_setting("BOXAGENT_WUWA_SCENE_VISION") or "0")
        .strip()
        .lower()
        not in {"0", "false", "no", "off"},
        vision_bundle=(
            (ROOT / Path(vision_bundle).expanduser()).resolve() if vision_bundle else None
        ),
    )
