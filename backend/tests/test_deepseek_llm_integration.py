"""DeepSeek LLM integration tests (no live external network calls)."""

from __future__ import annotations

import json
from typing import Any

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.app.core import llm_client
from backend.app.db.connection import db_session
from backend.app.main import app

_ADMIN_USER = {
    "user_id": "TEST-ADMIN",
    "username": "admin",
    "display_name": "管理员",
    "role": "管理层",
    "authenticated": True,
}


def _clear_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "LLM_API_KEY",
        "LLM_BASE_URL",
        "LLM_MODEL",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL",
        "DASHSCOPE_API_KEY",
        "DASHSCOPE_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)


def test_deepseek_env_fallback_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek-12345678")

    cfg = llm_client.get_effective_llm_config(conn=None)
    assert cfg.configured is True
    assert cfg.provider_preset == "deepseek"
    assert cfg.base_url == "https://api.deepseek.com/v1"
    assert cfg.model == "deepseek-chat"
    assert cfg.api_key == "sk-test-deepseek-12345678"
    assert cfg.source == "env"


def test_deepseek_reasoner_params_and_agno_model(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek-reasoner")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-reasoner")

    cfg = llm_client.get_effective_llm_config(conn=None)
    assert cfg.model == "deepseek-reasoner"

    captured_payloads: list[dict[str, Any]] = []

    def fake_post_with_retry(endpoint: str, *, headers: dict[str, str], payload: dict[str, Any], timeout: float, max_retries: int):
        captured_payloads.append(dict(payload))
        return (
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps({"ok": True, "note": "deepseek"}),
                        }
                    }
                ]
            },
            "",
        )

    monkeypatch.setattr(llm_client, "_post_with_retry", fake_post_with_retry)

    with db_session() as conn:
        # Ensure DB llm_config does not override env during this test
        conn.execute("DELETE FROM llm_config WHERE id = 1")
        parsed, mode = llm_client.chat_json(conn, system_prompt="sys", user_prompt="usr")
        assert parsed == {"ok": True, "note": "deepseek"}
        assert mode == "llm:deepseek-reasoner"
        assert "temperature" not in captured_payloads[-1]

        data, eff_cfg, err = llm_client.chat_with_tools_ex(
            conn,
            messages=[{"role": "user", "content": "hi"}],
            tools_schema=[],
        )
        assert data is not None
        assert err == ""
        assert eff_cfg.model == "deepseek-reasoner"
        assert "temperature" not in captured_payloads[-1]
        assert captured_payloads[-1]["max_tokens"] == 2048

    agno_r = llm_client.build_agno_model(cfg)
    assert agno_r.id == "deepseek-reasoner"
    assert agno_r.max_tokens == 2048
    assert agno_r.timeout == 45.0
    assert agno_r.temperature is None

    chat_cfg = llm_client.RuntimeLLMConfig(
        provider_preset="deepseek",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-test-chat",
        model="deepseek-chat",
        temperature=0.1,
        enabled=True,
        source="env",
    )
    agno_c = llm_client.build_agno_model(chat_cfg)
    assert agno_c.id == "deepseek-chat"
    assert agno_c.max_tokens == 900
    assert agno_c.timeout == 30.0
    assert agno_c.temperature == 0.1


def test_config_llm_api_save_mask_validate_and_test(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(app)

    # Save snapshot of original llm_config row to restore after test
    with db_session() as conn:
        orig_row = conn.execute("SELECT * FROM llm_config WHERE id = 1").fetchone()
        orig_dict = dict(orig_row) if orig_row else None

    try:
        with patch("backend.app.api.auth_guard.resolve_request_user", return_value=_ADMIN_USER):
            # 1. Invalid non-ASCII API key returns 422 instead of 500
            bad_resp = client.put(
                "/api/v1/config/llm",
                json={
                    "provider_preset": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "中文错误密钥",
                    "temperature": 0.1,
                    "enabled": True,
                },
            )
            assert bad_resp.status_code == 422

            # 2. Valid DeepSeek config is saved encrypted at rest and masked on GET
            save_resp = client.put(
                "/api/v1/config/llm",
                json={
                    "provider_preset": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-deepseek-unit-test-9999",
                    "temperature": 0.1,
                    "enabled": True,
                },
            )
            assert save_resp.status_code == 200
            saved_data = save_resp.json()["data"]
            assert saved_data["provider_preset"] == "deepseek"
            assert saved_data["model"] == "deepseek-chat"
            assert saved_data["has_api_key"] is True
            assert "****" in saved_data["api_key_masked"]
            assert "unit-test" not in saved_data["api_key_masked"]
            assert saved_data["presets"][0]["id"] == "deepseek"
            assert "deepseek-chat" in saved_data["presets"][0]["models"]
            assert "deepseek-reasoner" in saved_data["presets"][0]["models"]

            with db_session() as conn:
                row = conn.execute("SELECT api_key FROM llm_config WHERE id = 1").fetchone()
                assert row is not None
                assert str(row["api_key"]).startswith("enc:v1:")

            # 3. Mock httpx.Client.post for both deepseek-chat and deepseek-reasoner connectivity tests
            seen_bodies: list[dict[str, Any]] = []

            class _FakeResp:
                def __init__(self, status_code: int, body: dict[str, Any]) -> None:
                    self.status_code = status_code
                    self._body = body

                def json(self) -> dict[str, Any]:
                    return self._body

            class _FakeClient:
                def __init__(self, *args: Any, **kwargs: Any) -> None:
                    pass

                def __enter__(self) -> "_FakeClient":
                    return self

                def __exit__(self, *args: Any) -> None:
                    return None

                def post(self, url: str, headers: dict[str, str], json: dict[str, Any]) -> _FakeResp:
                    seen_bodies.append(dict(json))
                    if json["model"] == "deepseek-reasoner":
                        return _FakeResp(
                            200,
                            {"choices": [{"message": {"content": "", "reasoning_content": "OK from R1"}}]},
                        )
                    return _FakeResp(200, {"choices": [{"message": {"content": "OK"}}]})

            monkeypatch.setattr(llm_client.httpx, "Client", _FakeClient)
            monkeypatch.setattr(llm_client, "validate_llm_target_url", lambda url, preset="": url)

            t_chat = client.post(
                "/api/v1/config/llm/test",
                json={
                    "provider_preset": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "",
                },
            )
            assert t_chat.status_code == 200
            assert t_chat.json()["data"]["ok"] is True
            assert t_chat.json()["data"]["reply_preview"] == "OK"
            assert seen_bodies[-1]["temperature"] == 0
            assert seen_bodies[-1]["max_tokens"] == 16

            t_reason = client.post(
                "/api/v1/config/llm/test",
                json={
                    "provider_preset": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-reasoner",
                    "api_key": "",
                },
            )
            assert t_reason.status_code == 200
            assert t_reason.json()["data"]["ok"] is True
            assert "OK from R1" in t_reason.json()["data"]["reply_preview"]
            assert "temperature" not in seen_bodies[-1]
            assert seen_bodies[-1]["max_tokens"] == 64
    finally:
        with db_session() as conn:
            if orig_dict is None:
                conn.execute("DELETE FROM llm_config WHERE id = 1")
            else:
                cols = list(orig_dict.keys())
                placeholders = ", ".join("?" for _ in cols)
                conn.execute(
                    f"INSERT OR REPLACE INTO llm_config ({', '.join(cols)}) VALUES ({placeholders})",
                    [orig_dict[c] for c in cols],
                )
