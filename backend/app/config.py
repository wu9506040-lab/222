"""平台运行配置：读取 .env 与环境变量，集中管理路径与大模型连接参数。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv(path: Path) -> None:
    """轻量读取根目录 .env（不覆盖已设置的进程环境变量）。"""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv(PROJECT_ROOT / ".env")


def _env_flag(name: str, default: bool = False) -> bool:
    """解析布尔型环境变量：1/true/yes/on 为真，0/false/no/off 为假，其余回落默认值。"""
    raw = os.environ.get(name, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default

# 品牌集中配置：改这里（或同名环境变量）即可整体换名，业务代码禁止再硬编码产品名
APP_VERSION = "14.2.0"
BRAND_NAME = os.getenv("APP_BRAND_NAME", "产销一体智能平台")
BRAND_SHORT_NAME = os.getenv("APP_BRAND_SHORT_NAME", "产销一体")
BRAND_TAGLINE = os.getenv("APP_BRAND_TAGLINE", "需求预测 · 库存齐套 · 智能排产")


@dataclass(frozen=True)
class LLMSettings:
    api_key: str
    base_url: str
    model: str

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.base_url and self.model)


@dataclass(frozen=True)
class Settings:
    project_root: Path
    var_dir: Path
    db_path: Path
    exports_dir: Path
    uploads_dir: Path
    seed_data_dir: Path
    llm: LLMSettings
    database_url: str = ""
    platform_env: str = "development"
    # 启动模式：demo（默认开发/体验模式，空库自动加载演示包） | blank（生产交付空账套模式，0 业务数据）
    bootstrap_mode: str = "demo"
    default_as_of_date: str = ""
    # 连接器允许访问的内网 CIDR 白名单（如 10.0.0.0/8,192.168.1.0/24）；永远禁止 loopback 与云元数据
    connector_allowed_cidrs: tuple[str, ...] = ()
    # 演示类开关：默认全部关闭，仅在显式环境变量 + 本地开发环境下放行
    allow_demo_auth: bool = False
    demo_quick_switch: bool = False
    demo_mode: bool = False
    max_upload_mb: int = 20
    cors_origins: tuple[str, ...] = ("http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:3001", "http://127.0.0.1:3001", "http://localhost:5173")

    @property
    def allow_demo_role_switch(self) -> bool:
        """向后兼容只读别名：旧代码引用保留，新逻辑请使用 demo_quick_switch / demo_mode。"""
        return self.demo_quick_switch and self.demo_mode and self.platform_env != "production"


def get_settings() -> Settings:
    var_dir_env = os.environ.get("PLATFORM_VAR_DIR", "var")
    var_dir = Path(var_dir_env)
    if not var_dir.is_absolute():
        var_dir = PROJECT_ROOT / var_dir

    db_env = os.environ.get("PLATFORM_DB_PATH", "")
    db_path = Path(db_env) if db_env else (var_dir / "platform.db")
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path

    seed_env = os.environ.get("PLATFORM_SEED_DATA_DIR", "数据")
    seed_dir = Path(seed_env)
    if not seed_dir.is_absolute():
        seed_dir = PROJECT_ROOT / seed_dir

    llm = LLMSettings(
        api_key=os.environ.get("LLM_API_KEY", "").strip(),
        base_url=os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").strip(),
        model=os.environ.get("LLM_MODEL", "gpt-4o-mini").strip(),
    )

    cors_raw = os.environ.get(
        "PLATFORM_CORS_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000,http://localhost:3001,http://127.0.0.1:3001,http://localhost:5173",
    )
    cors_origins = tuple(x.strip() for x in cors_raw.split(",") if x.strip()) or ("*",)

    platform_env = os.environ.get("PLATFORM_ENV", "development").strip().lower()
    raw_boot = os.environ.get("PLATFORM_BOOTSTRAP", "demo").strip().lower()
    bootstrap_mode = "blank" if raw_boot == "blank" else "demo"
    default_as_of_date = os.environ.get("PLATFORM_AS_OF_DATE", "").strip()[:10]
    cidrs_raw = os.environ.get("CONNECTOR_ALLOWED_CIDRS", "").strip()
    connector_allowed_cidrs = tuple(x.strip() for x in cidrs_raw.split(",") if x.strip())
    # 演示访客放行：仅显式 ALLOW_DEMO_AUTH=true 且处于本地开发环境时生效，默认关闭
    allow_demo_auth = _env_flag("ALLOW_DEMO_AUTH", False) and platform_env == "development"
    demo_quick_switch = _env_flag("DEMO_QUICK_SWITCH", False)
    demo_mode = _env_flag("DEMO_MODE", False)

    return Settings(
        project_root=PROJECT_ROOT,
        var_dir=var_dir,
        db_path=db_path,
        exports_dir=var_dir / "exports",
        uploads_dir=var_dir / "uploads",
        seed_data_dir=seed_dir,
        llm=llm,
        database_url=os.environ.get("DATABASE_URL", "").strip(),
        platform_env=platform_env,
        bootstrap_mode=bootstrap_mode,
        default_as_of_date=default_as_of_date,
        connector_allowed_cidrs=connector_allowed_cidrs,
        allow_demo_auth=allow_demo_auth,
        demo_quick_switch=demo_quick_switch,
        demo_mode=demo_mode,
        max_upload_mb=int(os.environ.get("PLATFORM_MAX_UPLOAD_MB", "20")),
        cors_origins=cors_origins,
    )
