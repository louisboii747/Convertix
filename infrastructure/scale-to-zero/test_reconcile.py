from unittest.mock import Mock
import pytest
from reconcile import reconcile


@pytest.mark.parametrize("visible,inflight,delayed,desired,expected", [
    (0,0,0,0,False),(1,0,0,0,True),(0,1,0,0,True),(0,0,1,0,True),(1,0,0,2,False)
])
def test_reconcile(visible,inflight,delayed,desired,expected):
    sqs, ecs = Mock(), Mock()
    sqs.get_queue_attributes.return_value = {"Attributes": {
        "ApproximateNumberOfMessages": str(visible),
        "ApproximateNumberOfMessagesNotVisible": str(inflight),
        "ApproximateNumberOfMessagesDelayed": str(delayed)}}
    ecs.describe_services.return_value = {"services": [{"status":"ACTIVE","desiredCount":desired}]}
    assert reconcile(sqs,ecs,"queue","cluster","service")["woke"] is expected
    if expected:
        ecs.update_service.assert_called_once_with(cluster="cluster",service="service",desiredCount=1)
    else:
        ecs.update_service.assert_not_called()
