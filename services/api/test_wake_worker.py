from unittest.mock import Mock
import pytest
import lambda_base as base
import lambda_function as entrypoint


def test_wake_disabled(monkeypatch):
    monkeypatch.delenv("WORKER_ECS_CLUSTER", raising=False)
    client = Mock()
    monkeypatch.setattr(base.boto3, "client", client)
    base.wake_worker_after_enqueue()
    client.assert_not_called()


@pytest.mark.parametrize("desired", [0, 1, 2])
def test_wake_only_when_stopped(monkeypatch, desired):
    monkeypatch.setenv("WORKER_ECS_CLUSTER", "cluster")
    monkeypatch.setenv("WORKER_ECS_SERVICE", "service")
    ecs = Mock()
    ecs.describe_services.return_value = {"services": [{"status": "ACTIVE", "desiredCount": desired}]}
    monkeypatch.setattr(base.boto3, "client", Mock(return_value=ecs))
    base.wake_worker_after_enqueue()
    if desired == 0:
        ecs.update_service.assert_called_once_with(cluster="cluster", service="service", desiredCount=1)
    else:
        ecs.update_service.assert_not_called()


def test_wake_failure_is_best_effort(monkeypatch):
    monkeypatch.setenv("WORKER_ECS_CLUSTER", "cluster")
    monkeypatch.setenv("WORKER_ECS_SERVICE", "service")
    monkeypatch.setattr(base.boto3, "client", Mock(side_effect=RuntimeError("offline")))
    base.wake_worker_after_enqueue()
