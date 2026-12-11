import json
from unittest.mock import Mock
import pytest
import worker


def test_protection_disabled(monkeypatch):
    monkeypatch.delenv("WORKER_SCALE_TO_ZERO", raising=False)
    opener = Mock()
    monkeypatch.setattr(worker, "urlopen", opener)
    worker.set_task_protection(True)
    opener.assert_not_called()


def test_protection_acquired_and_released(monkeypatch):
    set_protection = Mock()
    monkeypatch.setattr(worker, "set_task_protection", set_protection)
    with pytest.raises(ValueError):
        with worker.protected_poll():
            raise ValueError("failed conversion")
    assert [c.args for c in set_protection.call_args_list] == [(True,), (False,)]


def test_protection_failure_prevents_consumption(monkeypatch):
    monkeypatch.setattr(worker, "set_task_protection", Mock(side_effect=RuntimeError("denied")))
    with pytest.raises(RuntimeError):
        with worker.protected_poll():
            pytest.fail("must not consume work")


def test_agent_response_must_confirm_protection(monkeypatch):
    monkeypatch.setenv("WORKER_SCALE_TO_ZERO", "1")
    monkeypatch.setenv("ECS_AGENT_URI", "http://localhost:1234")
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.read.return_value = json.dumps({"failure": {"Reason": "TASK_NOT_VALID"}})
    monkeypatch.setattr(worker, "urlopen", Mock(return_value=response))
    with pytest.raises(RuntimeError):
        worker.set_task_protection(True)
