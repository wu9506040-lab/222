"""统一 LLM 客户端与运行时模型配置管理（支持 OpenAI 兼容 API 与本地 Ollama，无 Key 时安全返回 None 触发降级）。"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from backend.app.config import get_settings
from backend.app.db.connection import append_audit, now_iso
from backend.app.db.security import decrypt_secret, encrypt_secret

# 轻量内存熔断器：连续 3 次上游模型异常自动熔断 60 秒，避免用户请求空等 25s 超时
_CB_LOCK = threading.Lock()
_CB_FAIL_THRESHOLD = 3
_CB_COOLDOWN_SEC = 60.0
_cb_consecutive_failures = 0
_cb_open_until = 0.0
_cb_last_error = ""


def reset_circuit_breaker() -> None:
    global _cb_consecutive_failures, _cb_open_until, _cb_last_error
    with _CB_LOCK:
        _cb_consecutive_failures = 0
        _cb_open_until = 0.0
        _cb_last_error = ""


def get_circuit_state() -> dict[str, Any]:
    with _CB_LOCK:
        now = time.monotonic()
        is_open = now < _cb_open_until
        return {
            "open": is_open,
            "consecutive_failures": _cb_consecutive_failures,
            "cooldown_remaining_sec": round(max(0.0, _cb_open_until - now), 1),
            "last_error": _cb_last_error,
        }


def _record_cb_success() -> None:
    global _cb_consecutive_failures, _cb_open_until, _cb_last_error
    with _CB_LOCK:
        _cb_consecutive_failures = 0
        _cb_open_until = 0.0
        _cb_last_error = ""


def _record_cb_failure(reason: str) -> None:
    global _cb_consecutive_failures, _cb_open_until, _cb_last_error
    with _CB_LOCK:
        _cb_consecutive_failures += 1
        _cb_last_error = reason[:160]
        if _cb_consecutive_failures >= _CB_FAIL_THRESHOLD:
            _cb_open_until = time.monotonic() + _CB_COOLDOWN_SEC


def is_llm_endpoint_reachable(base_url: str, *, timeout: float = 1.0) -> tuple[bool, str]:
    """快速 TCP 连通性预检（≤1s），防止上游 LLM 不可达时阻塞 25s+。"""
    url = (base_url or "").strip()
    if not url:
        return False, "empty_base_url"
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip()
    if not host:
        return False, "invalid_host"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except OSError as exc:
        return False, f"tcp_unreachable:{type(exc).__name__}"


def _post_with_retry(
    endpoint: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
    max_retries: int = 1,
) -> tuple[dict[str, Any] | None, str]:
    """带指数退避重试与熔断保护的统一 OpenAI 兼容请求发送器（连接失败快速降级）。"""
    if time.monotonic() < _cb_open_until:
        return None, f"circuit_breaker_open ({_cb_last_error})"

    last_err = ""
    for attempt in range(max_retries + 1):
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=1.5)) as client:
                resp = client.post(endpoint, headers=headers, json=payload)
            if resp.status_code == 200:
                _record_cb_success()
                return resp.json(), ""
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                last_err = f"HTTP_{resp.status_code}"
                time.sleep(0.25 * (2 ** attempt))
                continue
            last_err = f"HTTP_{resp.status_code}: {resp.text[:120]}"
            _record_cb_failure(last_err)
            return None, last_err
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            last_err = f"{type(exc).__name__}"
            _record_cb_failure(last_err)
            return None, last_err
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_err = f"{type(exc).__name__}"
            if attempt < max_retries:
                time.sleep(0.25 * (2 ** attempt))
                continue
            _record_cb_failure(last_err)
            return None, last_err
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {str(exc)[:100]}"
            _record_cb_failure(last_err)
            return None, last_err
    _record_cb_failure(last_err or "unknown_error")
    return None, last_err or "unknown_error"

PROVIDER_PRESETS: list[dict[str, Any]] = [
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "requires_key": True,
    },
    {
        "id": "qwen",
        "name": "通义千问 (DashScope)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "models": ["qwen-plus", "qwen-max", "qwen-turbo"],
        "requires_key": True,
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "models": ["gpt-4o-mini", "gpt-4o"],
        "requires_key": True,
    },
    {
        "id": "doubao",
        "name": "火山方舟 / 豆包",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "default_model": "doubao-1-5-pro-32k-250115",
        "models": ["doubao-1-5-pro-32k-250115"],
        "requires_key": True,
    },
    {
        "id": "ollama",
        "name": "本地 Ollama（私有化部署）",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5:14b",
        "models": ["qwen2.5:14b", "deepseek-r1:14b"],
        "requires_key": False,
    },
    {
        "id": "custom",
        "name": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "default_model": "",
        "models": [],
        "requires_key": True,
    },
]


def _is_reasoning_model(model: str) -> bool:
    ml = (model or "").strip().lower()
    return ("reasoner" in ml) or ("deepseek-r1" in ml) or ml.startswith(("o1", "o3"))


def _infer_preset_from_env(base_url: str, model: str) -> str:
    u = (base_url or "").lower()
    m = (model or "").lower()
    if "deepseek" in u or m.startswith("deepseek"):
        return "deepseek"
    if "dashscope" in u or m.startswith("qwen"):
        return "qwen"
    if "openai.com" in u or m.startswith(("gpt-", "o1", "o3")):
        return "openai"
    if "volces.com" in u or "doubao" in m:
        return "doubao"
    if "11434" in u or "ollama" in u:
        return "ollama"
    return "custom"


@dataclass(frozen=True)
class RuntimeLLMConfig:
    provider_preset: str
    base_url: str
    api_key: str
    model: str
    temperature: float
    enabled: bool
    source: str  # "db" | "env" | "unconfigured"

    @property
    def configured(self) -> bool:
        if not self.enabled:
            return False
        if not (self.base_url and self.model):
            return False
        if self.provider_preset == "ollama" or "127.0.0.1" in self.base_url or "localhost" in self.base_url:
            return True
        if not self.api_key:
            return False
        try:
            self.api_key.encode("ascii")
        except UnicodeEncodeError:
            return False
        return True


def _mask_key(raw: str) -> str:
    if not raw:
        return ""
    if len(raw) <= 8:
        return "****"
    return f"{raw[:4]}****{raw[-4:]}"


def get_effective_llm_config(conn: sqlite3.Connection | None = None) -> RuntimeLLMConfig:
    """读取当前生效的模型配置：优先 SQLite 可视化配置，其次 .env 环境变量。"""
    if conn is not None:
        from backend.app.db.adapter import safe_execute_optional

        cur = safe_execute_optional(conn, "SELECT * FROM llm_config WHERE id = 1")
        row = cur.fetchone() if cur is not None else None
        if row is not None and (str(row["base_url"] or "").strip() or str(row["api_key"] or "").strip()):
            return RuntimeLLMConfig(
                provider_preset=str(row["provider_preset"] or "custom"),
                base_url=str(row["base_url"] or "").strip(),
                api_key=decrypt_secret(str(row["api_key"] or "").strip()),
                model=str(row["model"] or "").strip(),
                temperature=float(row["temperature"] if row["temperature"] is not None else 0.1),
                enabled=bool(row["enabled"]),
                source="db",
            )

    env_llm = get_settings().llm
    if env_llm.configured:
        return RuntimeLLMConfig(
            provider_preset=_infer_preset_from_env(env_llm.base_url, env_llm.model),
            base_url=env_llm.base_url,
            api_key=env_llm.api_key,
            model=env_llm.model,
            temperature=0.1,
            enabled=True,
            source="env",
        )

    deepseek_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if deepseek_key:
        return RuntimeLLMConfig(
            provider_preset="deepseek",
            base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").strip() or "https://api.deepseek.com/v1",
            api_key=deepseek_key,
            model=os.environ.get("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat",
            temperature=0.1,
            enabled=True,
            source="env",
        )

    ds_key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if ds_key:
        return RuntimeLLMConfig(
            provider_preset="qwen",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            api_key=ds_key,
            model=os.environ.get("DASHSCOPE_MODEL", "qwen-plus").strip() or "qwen-plus",
            temperature=0.1,
            enabled=True,
            source="env",
        )

    return RuntimeLLMConfig(
        provider_preset="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key="",
        model="deepseek-chat",
        temperature=0.1,
        enabled=False,
        source="unconfigured",
    )


def get_public_llm_config(conn: sqlite3.Connection) -> dict[str, Any]:
    """返回脱敏后的模型配置视图供前端管理页展示。"""
    eff = get_effective_llm_config(conn)
    row = conn.execute("SELECT last_test_status, last_test_at, updated_at FROM llm_config WHERE id = 1").fetchone()
    return {
        "provider_preset": eff.provider_preset,
        "base_url": eff.base_url,
        "model": eff.model,
        "temperature": eff.temperature,
        "enabled": eff.enabled,
        "configured": eff.configured,
        "source": eff.source,
        "has_api_key": bool(eff.api_key),
        "api_key_masked": _mask_key(eff.api_key),
        "last_test_status": str(row["last_test_status"]) if row else "",
        "last_test_at": str(row["last_test_at"]) if row else "",
        "updated_at": str(row["updated_at"]) if row else "",
        "presets": PROVIDER_PRESETS,
    }


def save_llm_config(
    conn: sqlite3.Connection,
    *,
    provider_preset: str,
    base_url: str,
    model: str,
    api_key: str | None = None,
    temperature: float = 0.1,
    enabled: bool = True,
    actor: str = "管理员",
) -> dict[str, Any]:
    """保存可视化模型配置（如果前端未重新填写 api_key，则保留原密钥）。"""
    existing = conn.execute("SELECT api_key FROM llm_config WHERE id = 1").fetchone()
    old_key = str(existing["api_key"]) if existing else ""
    if api_key is None or api_key.strip() == "" or "****" in api_key:
        final_key = encrypt_secret(decrypt_secret(old_key)) if old_key else ""
    elif api_key.strip() == "__CLEAR__":
        final_key = ""
    else:
        cleaned_key = api_key.strip()
        try:
            cleaned_key.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("API Key 仅允许 ASCII 字符，请检查是否误粘贴了中文或非密钥文本") from exc
        final_key = encrypt_secret(cleaned_key)

    ts = now_iso()
    conn.execute(
        """
        INSERT INTO llm_config (id, provider_preset, base_url, api_key, model, temperature, enabled, updated_at)
        VALUES (1, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            provider_preset = excluded.provider_preset,
            base_url = excluded.base_url,
            api_key = excluded.api_key,
            model = excluded.model,
            temperature = excluded.temperature,
            enabled = excluded.enabled,
            updated_at = excluded.updated_at
        """,
        (provider_preset.strip(), base_url.strip(), final_key, model.strip(), float(temperature), 1 if enabled else 0, ts),
    )
    append_audit(
        conn,
        actor=actor,
        action_type="AI模型配置变更",
        target_obj=f"{provider_preset}/{model.strip()}",
        before_val="旧模型配置",
        after_val=f"base_url={base_url.strip()} enabled={enabled}",
        approval_status="已生效",
        notes="前端配置大模型连接参数",
    )
    return get_public_llm_config(conn)


def validate_llm_target_url(raw_url: str, *, preset: str = "") -> str:
    """防 SSRF 校验：仅允许 http/https，拦截云元数据与非白名单内网/回环地址。"""
    url = (raw_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("非法的 Base URL：仅支持 http/https 协议且必须包含合法主机名")
    host = parsed.hostname.strip().lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    host_port = f"{host}:{port}"

    # 显式拦截云元数据地址（最高优先级，先于本地白名单 #088）
    if host in ("169.254.169.254", "metadata.google.internal", "100.100.100.200"):
        raise ValueError("安全拦截：禁止探测云元数据或受限内网地址")

    # 私有化本地模型显式白名单（强制精确匹配 host:port，防止裸 host 绕过端口限制）
    allow_raw = os.environ.get("LLM_ALLOWED_LOCAL_HOSTS", "127.0.0.1:11434,localhost:11434")
    allowed_local = {x.strip().lower() for x in allow_raw.split(",") if ":" in x.strip()}
    if host_port in allowed_local:
        return url

    # 检查字面 IP 或 DNS 解析后的 IP 是否落在私网/回环/链路本地段
    ips: list[ipaddress._BaseAddress] = []
    try:
        ips.append(ipaddress.ip_address(host))
    except ValueError:
        try:
            for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
                addr = info[4][0]
                ips.append(ipaddress.ip_address(addr))
        except OSError:
            # 离线环境 DNS 不可达时对公网域名不误杀，但拒绝 .local / localhost 变体
            if host in ("localhost",) or host.endswith((".local", ".internal")):
                raise ValueError(f"安全拦截：主机 {host} 不在本地白名单 LLM_ALLOWED_LOCAL_HOSTS 中")

    for ip in ips:
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ValueError(
                f"安全拦截：禁止向内网/回环地址 ({ip}) 发起探活请求；如需连接私有化 Ollama/vLLM，请将该地址加入环境变量 LLM_ALLOWED_LOCAL_HOSTS"
            )
    return url


def test_llm_connection(
    conn: sqlite3.Connection,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    provider_preset: str | None = None,
) -> dict[str, Any]:
    """向目标 OpenAI 兼容端点发一次轻量探活请求，返回耗时与结果。"""
    eff = get_effective_llm_config(conn)
    target_url = (base_url or eff.base_url).strip()
    target_model = (model or eff.model).strip()
    preset = (provider_preset or eff.provider_preset).strip()
    if api_key and "****" not in api_key:
        target_key = api_key.strip()
    else:
        target_key = eff.api_key

    is_local = preset == "ollama" or "127.0.0.1" in target_url or "localhost" in target_url
    if not target_url or not target_model:
        return {"ok": False, "error": "请先填写 Base URL 与 Model 名称", "latency_ms": 0}
    try:
        target_url = validate_llm_target_url(target_url, preset=preset)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "latency_ms": 0}
    if not target_key and not is_local:
        return {"ok": False, "error": "当前云端模型未填写 API Key（本地 Ollama 无需 Key）", "latency_ms": 0}

    endpoint = target_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if target_key:
        headers["Authorization"] = f"Bearer {target_key}"
    elif is_local:
        headers["Authorization"] = "Bearer ollama"

    is_reasoning = _is_reasoning_model(target_model)
    test_payload: dict[str, Any] = {
        "model": target_model,
        "messages": [{"role": "user", "content": "请回复 OK"}],
        "max_tokens": 64 if is_reasoning else 16,
    }
    if not is_reasoning:
        test_payload["temperature"] = 0

    t0 = time.perf_counter()
    try:
        with httpx.Client(timeout=httpx.Timeout(20.0, connect=5.0), follow_redirects=False) as client:
            resp = client.post(
                endpoint,
                headers=headers,
                json=test_payload,
            )
        ms = int((time.perf_counter() - t0) * 1000)
        if resp.status_code >= 400:
            err_cat = "auth_failed" if resp.status_code in (401, 403) else ("rate_limited" if resp.status_code == 429 else f"http_{resp.status_code}")
            detail = ""
            try:
                err_obj = (resp.json() or {}).get("error")
                raw_detail = str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj or "").strip()
                if target_key and target_key in raw_detail:
                    raw_detail = raw_detail.replace(target_key, "***")
                if raw_detail:
                    detail = f"：{raw_detail[:100]}"
            except Exception:
                detail = ""
            err_msg = f"上游模型返回错误（{err_cat}）{detail}"
            status_str = f"失败 ({resp.status_code})"
            ok_flag = False
            reply = ""
        else:
            data = resp.json()
            msg = ((data.get("choices") or [{}])[0].get("message") or {})
            reply = str(msg.get("content") or msg.get("reasoning_content") or "").strip()
            ok_flag = True
            err_msg = ""
            status_str = f"连通正常 ({ms}ms)"
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        ok_flag = False
        err_msg = f"连接失败（{type(exc).__name__}）"
        status_str = "连接超时或拒绝"
        reply = ""

    # 若已有配置记录则刷新测试状态
    if conn.execute("SELECT 1 FROM llm_config WHERE id = 1").fetchone():
        conn.execute(
            "UPDATE llm_config SET last_test_status = ?, last_test_at = ? WHERE id = 1",
            (status_str, now_iso()),
        )

    return {
        "ok": ok_flag,
        "model": target_model,
        "base_url": target_url,
        "latency_ms": ms,
        "reply_preview": reply[:80],
        "error": err_msg,
    }


def _extract_json_block(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", cleaned)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None


def chat_json(
    conn: sqlite3.Connection,
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float | None = None,
    timeout: float = 22.0,
) -> tuple[dict[str, Any] | None, str]:
    """调用当前生效的 LLM 并解析结构化 JSON；未配置或失败时返回 (None, 'local_fallback')。"""
    cfg = get_effective_llm_config(conn)
    if not cfg.configured:
        return None, "local_fallback"

    endpoint = cfg.base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    else:
        headers["Authorization"] = "Bearer ollama"

    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if not _is_reasoning_model(cfg.model):
        payload["temperature"] = cfg.temperature if temperature is None else temperature
    data, _err = _post_with_retry(endpoint, headers=headers, payload=payload, timeout=timeout, max_retries=1)
    if data is None:
        return None, "local_fallback"
    content = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    parsed = _extract_json_block(content)
    if parsed is None:
        return None, "local_fallback"
    return parsed, f"llm:{cfg.model}"


def chat_with_tools_ex(
    conn: sqlite3.Connection,
    *,
    messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    tool_choice: str = "auto",
    temperature: float | None = None,
    timeout: float = 25.0,
) -> tuple[dict[str, Any] | None, RuntimeLLMConfig, str]:
    """带重试、熔断器与降级原因返回的 OpenAI 兼容 Function Calling 请求。"""
    cfg = get_effective_llm_config(conn)
    if not cfg.configured:
        return None, cfg, "llm_unconfigured"

    endpoint = cfg.base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    else:
        headers["Authorization"] = "Bearer ollama"

    is_reasoning = _is_reasoning_model(cfg.model)
    body: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "max_tokens": 2048 if is_reasoning else 850,
    }
    if not is_reasoning:
        body["temperature"] = cfg.temperature if temperature is None else temperature
    if tools_schema and tool_choice != "none":
        body["tools"] = tools_schema
        body["tool_choice"] = tool_choice

    data, err = _post_with_retry(endpoint, headers=headers, payload=body, timeout=max(timeout, 35.0), max_retries=1)
    return data, cfg, err


def chat_with_tools(
    conn: sqlite3.Connection,
    *,
    messages: list[dict[str, Any]],
    tools_schema: list[dict[str, Any]],
    temperature: float | None = None,
    timeout: float = 25.0,
) -> tuple[dict[str, Any] | None, RuntimeLLMConfig]:
    """向后兼容的单轮 Function Calling 封装。"""
    data, cfg, _ = chat_with_tools_ex(
        conn,
        messages=messages,
        tools_schema=tools_schema,
        temperature=temperature,
        timeout=timeout,
    )
    return data, cfg


def build_agno_model(cfg: RuntimeLLMConfig) -> Any:
    """完全模型无关的 Agno OpenAILike 工厂：动态适配百炼/DeepSeek/OpenAI/火山方舟/Ollama/vLLM/任意 OpenAI 兼容网关。"""
    from agno.models.openai.like import OpenAILike

    api_key = cfg.api_key or "ollama-local"
    is_r = _is_reasoning_model(cfg.model)
    model_kwargs: dict[str, Any] = {
        "id": cfg.model,
        "name": f"{cfg.provider_preset}:{cfg.model}",
        "provider": cfg.provider_preset or "openai-compatible",
        "api_key": api_key,
        "base_url": cfg.base_url,
        "max_tokens": 2048 if is_r else 900,
        "timeout": 45.0 if is_r else 30.0,
        "max_retries": 0,
    }
    if not is_r:
        model_kwargs["temperature"] = cfg.temperature
    return OpenAILike(**model_kwargs)
