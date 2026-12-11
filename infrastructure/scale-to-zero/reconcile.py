"""Wake a stopped ECS service from direct SQS queue attributes."""
import os
import boto3


def reconcile(sqs, ecs, queue_url, cluster, service):
    attributes = sqs.get_queue_attributes(
        QueueUrl=queue_url, AttributeNames=["ApproximateNumberOfMessages",
            "ApproximateNumberOfMessagesNotVisible", "ApproximateNumberOfMessagesDelayed"]
    )["Attributes"]
    backlog = sum(int(attributes[name]) for name in (
        "ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible",
        "ApproximateNumberOfMessagesDelayed"))
    if backlog == 0:
        return {"backlog": 0, "woke": False}
    services = ecs.describe_services(cluster=cluster, services=[service])["services"]
    if len(services) != 1 or services[0].get("status") != "ACTIVE":
        raise RuntimeError("Worker service unavailable")
    if services[0]["desiredCount"] == 0:
        ecs.update_service(cluster=cluster, service=service, desiredCount=1)
        return {"backlog": backlog, "woke": True}
    return {"backlog": backlog, "woke": False}


def lambda_handler(event, context):
    return reconcile(boto3.client("sqs"), boto3.client("ecs"),
                     os.environ["QUEUE_URL"], os.environ["ECS_CLUSTER"],
                     os.environ["ECS_SERVICE"])
