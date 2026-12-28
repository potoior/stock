"""API 接口集成测试（需要本地服务运行于 18000，否则 skip）"""

import json
import os
import urllib.request

import pytest

BASE = os.environ.get("QUANT_API_BASE", "http://127.0.0.1:18000")


def _get(path):
    with urllib.request.urlopen(f"{BASE}{path}", timeout=10) as r:
        return r.status, json.loads(r.read())


@pytest.fixture(scope="module")
def api_up():
    try:
        status, _ = _get("/api/watchlist")
        return status == 200
    except Exception:
        return False


@pytest.mark.skipif(not os.environ.get("RUN_API_TESTS"), reason="仅当 RUN_API_TESTS=1 且本地服务运行时执行")
def test_watchlist(api_up):
    assert api_up, "本地服务未运行"
    status, data = _get("/api/watchlist")
    assert status == 200
    keys = {r["code"] for r in data.get("data", [])}
    assert "600789" in keys or bool(keys)


@pytest.mark.skipif(not os.environ.get("RUN_API_TESTS"), reason="仅当 RUN_API_TESTS=1 时执行")
def test_root_ok():
    with urllib.request.urlopen(f"{BASE}/", timeout=10) as r:
        assert r.status == 200


def test_api_token_auth_middleware(monkeypatch):
    """离线验证 QUANT_API_TOKEN 中间件保护写操作接口。"""
    from fastapi.testclient import TestClient

    import api

    client = TestClient(api.app)
    monkeypatch.setenv("QUANT_API_TOKEN", "secret-123")

    # 读接口仍可访问
    assert client.get("/health").status_code == 200
    # 无 token / 错误 token 拒绝写操作
    assert client.post("/api/agent/stop").status_code == 401
    assert client.post("/api/agent/stop", headers={"X-API-Token": "wrong"}).status_code == 401
    # 提取逻辑同时支持 Bearer 和 X-API-Token
    assert api._extract_api_token({"authorization": "Bearer secret-123"}) == "secret-123"
    assert api._extract_api_token({"x-api-token": "secret-123"}) == "secret-123"
