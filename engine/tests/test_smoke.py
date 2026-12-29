import pytest
from fastapi.testclient import TestClient
from unittest.mock import MagicMock

from main import app

client = TestClient(app)


def test_health_endpoint():
    """测试健康检查接口及能力协商协议"""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] in ["ok", "loading"]
    assert data["api_version"] == "1"
    assert data["index_version"] == "1"
    assert data["engine_version"] == "0.19.0"
    assert "continuous_idf" in data["capabilities"]
    assert "query_mode" in data["capabilities"]
    assert "note_scan_batch" in data["capabilities"]
    assert "model_profile" in data
    assert "embedding_model" in data


def test_ping_endpoint():
    """测试心跳接口"""
    response = client.get("/ping")
    assert response.status_code == 200
    assert "timestamp" in response.json()


def test_note_scan_rejects_oversized_single_batch():
    response = client.post(
        "/search/note-scan",
        json={"vault_id": "test-vault", "context_id": "note:test", "parts": ["part"] * 21},
    )
    assert response.status_code == 422


def test_permanent_embedding_load_failure_is_not_loading(monkeypatch):
    import main
    from types import SimpleNamespace

    monkeypatch.setattr(main, "embedding_service", SimpleNamespace(
        is_ready=False, load_error=RuntimeError("controlled permanent failure"),
        model_name="controlled", active_device=None
    ))
    for path in ["/health", "/ready"]:
        response = client.get(path)
        assert response.status_code == 200
        assert response.json()["status"] == "error"
        assert "failed to load" in response.json()["message"]


def test_metrics_endpoint():
    """测试指标接口"""
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "total_indexed_docs" in response.json()


def test_manual_maintenance_uses_configured_retention(monkeypatch):
    """Manual maintenance uses the requested grace period, or the current setting."""
    import main

    optimize = MagicMock()
    monkeypatch.setattr(main.storage, "optimize_database", optimize)
    monkeypatch.setattr(main.storage, "get_storage_metrics", lambda: 0)
    monkeypatch.setitem(main.METRICS, "current_retention_days", 7)

    response = client.post("/maintenance/run", json={"retention_days": 30})

    assert response.status_code == 200
    optimize.assert_called_once_with(retention_days=30)
    assert main.METRICS["current_retention_days"] == 30

    response = client.post("/maintenance/run")
    assert response.status_code == 200
    assert optimize.call_args_list[-1].kwargs == {"retention_days": 30}

    response = client.post("/maintenance/run", json={"retention_days": 0})
    assert response.status_code == 422
    assert optimize.call_count == 2


def test_ready_endpoint():
    """测试就绪检查接口"""
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] in ["ok", "loading"]


@pytest.mark.parametrize(("endpoint", "method", "payload"), [
    ("radar", "execute", {"context": {"text": "alpha"}}),
    ("note-scan", "execute_note_scan", {"parts": ["alpha"]}),
])
def test_search_type_error_does_not_repeat_work(monkeypatch, endpoint, method, payload):
    import main

    execute = MagicMock(side_effect=TypeError("internal error"))
    monkeypatch.setattr(main.radar_pipeline, method, execute)
    response = client.post(f"/search/{endpoint}", json={"vault_id": "v", "context_id": "ctx", **payload})
    assert response.status_code == 500
    execute.assert_called_once()
    assert callable(execute.call_args.kwargs["cancel_check"])


def test_auth_behavior(monkeypatch):
    """测试当环境变量设置 TOKEN 时的鉴权校验"""
    import main
    monkeypatch.setattr(main, "API_TOKEN", "secret-token")

    assert client.get("/ping").status_code == 401
    response = client.get("/ping", headers={"X-Semantix-Token": "secret-token"})
    assert response.status_code == 200
    assert response.json()["status"] == "alive"


def test_clear_index_vault_isolation(monkeypatch):
    """测试索引清空接口强制要求 vault_id，拒绝全局清空"""
    import main

    # 1. 缺省或空 vault_id 必须被拒绝
    resp_unscoped = client.post("/index/clear/request")
    assert resp_unscoped.status_code == 400
    assert "vault_id is required" in resp_unscoped.json()["detail"]

    resp_empty = client.post("/index/clear/request?vault_id=   ")
    assert resp_empty.status_code == 400

    # 2. 正确提供 vault_id 获取确认 token
    resp_scoped = client.post("/index/clear/request?vault_id=vault-a")
    assert resp_scoped.status_code == 200
    token = resp_scoped.json()["confirmation_token"]
    assert token

    # 3. 确认清空时 vault_id 不匹配必须被拒绝
    resp_mismatch = client.post(
        "/index/clear/confirm",
        json={"confirmation_token": token, "vault_id": "vault-b"}
    )
    assert resp_mismatch.status_code == 400

    # 重新请求一个 token 进行成功验证
    resp_scoped2 = client.post("/index/clear/request?vault_id=vault-a")
    token2 = resp_scoped2.json()["confirmation_token"]

    clear_mock = MagicMock()
    monkeypatch.setattr(main.storage, "clear_vault", clear_mock)

    resp_confirm = client.post(
        "/index/clear/confirm",
        json={"confirmation_token": token2, "vault_id": "vault-a"}
    )
    assert resp_confirm.status_code == 200
    clear_mock.assert_called_once_with("vault-a")
