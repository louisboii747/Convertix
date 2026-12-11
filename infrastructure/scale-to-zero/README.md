# Scale Convertix to zero — staged rollout

Do not set the live ECS minimum to zero until the worker and API changes are deployed and tested. The existing ECS service, scaling policies and API Lambda are not defined by the current Terraform environment; do not create replacements with the same names.

## Release order

1. Build and test the worker image and API package from the approved revision. Compare the deployed API and worker versions against the release source; don't overwrite unrelated deployed fixes. Record previous task definition/image, Lambda version/config, IAM policies, alarm configuration and scaling target.
2. Add ECS GetTaskProtection and UpdateTaskProtection for tasks in convertix-dev to the worker task role (restrict to cluster task ARNs, check authorization). Deploy worker with WORKER_SCALE_TO_ZERO=1 and keep service min=1. Verify protection can be acquired and cleared and messages are processed. The worker must not receive a message when protection fails. The visibility lease renews every 4 minutes during processing.
3. Add ECS DescribeServices/UpdateService scoped to convertix-dev-worker to the API Lambda role. Deploy the API with WORKER_ECS_CLUSTER=convertix-dev and WORKER_ECS_SERVICE=convertix-dev-worker. Both regular and PDF merge submissions enqueue durably first and then best-effort wake a worker. Failed wake must not discard the conversion.
4. Deploy reconcile.py as a separate Lambda (one-minute EventBridge schedule, reserved concurrency 1, short timeout). Give its execution role SQS GetQueueAttributes on convertix-dev-conversion-jobs, ECS DescribeServices and UpdateService on convertix-dev-worker, and scoped logging. Set QUEUE_URL, ECS_CLUSTER, ECS_SERVICE. Confirm successful invocations before proceeding. The reconciler only wakes, never stops a service; it covers API wake failures and delayed SQS CloudWatch metrics.
5. Replace the existing queue-empty alarm with metric math summing ApproximateNumberOfMessagesVisible, ApproximateNumberOfMessagesNotVisible and ApproximateNumberOfMessagesDelayed (AWS/SQS, QueueName=convertix-dev-conversion-jobs, Maximum, 60 seconds). Alarm only when the sum is below 1 for 5/5 consecutive periods; missing data notBreaching. Preserve its existing scale-in action. Retain existing visible-message scale-out alarm and max 2. Confirm existing alarm actions, IAM, and direct queue counts. Only then set autoscaling minimum to 0. Let the service scale down naturally.
6. Test from zero using a harmless real conversion through the deployed API, then test PDF merge, a long-running conversion, a second concurrent submission, and wake failure/reconciliation. Confirm actual downloaded output, no premature termination, no stuck queue, and return to zero after idle. Measure cold-start latency against the clients' timeouts.

## Rollback

Restore minimum and desired count to 1 immediately if wake or processing fails. Restore previous alarm and task definition/API version if needed (disable the new protection feature flag before removing IAM permissions); disable scheduled reconciliation only after the warm worker is healthy. Never purge the conversion queue. Keep existing images, roles and service configuration until verified.

## Limitations

First conversion after idle has a Fargate startup delay. SQS metrics and direct attributes are approximate. Task protection prevents normal ECS scale-in/deployment termination, not all failures. Retried work must remain safe. The one-minute scheduled wake is a fallback, not a latency guarantee. No claim of production readiness until deployment and end-to-end validation are complete.
