# iot-streaming-platform

IoT sensor data pipeline running on Kubernetes — devices push readings in, Kinesis moves them through, and four containerized services process, store, and alert on them. Built on AWS (ap-northeast-2) with Terraform.

**Status:** v1 (end-to-end pipeline) complete. v2 adds what it takes to *operate* it: consumers that resume from checkpoints instead of losing data on restart, a dead-letter queue, graceful shutdown, Prometheus metrics with alert rules and runbooks, hardened Kubernetes workloads with autoscaling, remote Terraform state, and a CI quality gate (tests, lint, IaC and image security scans). See [docs/06-reliability-and-operations.md](docs/06-reliability-and-operations.md).

## Why I built this

QuizLab (Project 1) was built entirely on managed, serverless AWS — Lambda, RDS, ElastiCache. This project picks up what QuizLab didn't touch: containers, Kubernetes, and self-managed orchestration.

VPC and EKS cluster boundaries are drawn as they actually are: Kinesis and DynamoDB sit outside the VPC, since nothing here uses VPC endpoints for them — pods reach both over their public endpoints through the NAT gateway.

## Architecture

<p align="center">
  <img src="docs/iot_diagram.png" alt="Architecture Diagram" width="80%">
</p>

## How it works

Four services sit in one EKS cluster, one namespace:

- **ingestion-api** (Node/Express) — receives sensor readings over HTTP and writes them to Kinesis
- **stream-processor** (Python) — consumes the Kinesis stream and persists readings to DynamoDB
- **alerting-service** (Python) — consumes Kinesis independently, checks readings against a threshold, and fires a Slack webhook when one is exceeded
- **read-api** (Node/Express) — read-only endpoint over DynamoDB (`/devices/:id/readings`, time range + pagination, always a Query, never a Scan)

Both consumers share one read loop (`services/common/iot_common`): per-shard checkpoints in DynamoDB, retries with backoff and jitter, a dead-letter queue (SQS) for records that keep failing, reshard detection, and SIGTERM handling. Delivery is at-least-once, and both handlers are idempotent.

API-facing services are Node, processing/decision services are Python. stream-processor and alerting-service each open their own Kinesis iterator rather than sharing a single reader — simpler than coordinating two consumers off one stream position, at the cost of each service re-reading the same records independently.

Devices themselves are simulated with a local script (`simulator.sh`) — no real hardware involved.

## Infrastructure

Terraform covers VPC (with free DynamoDB/S3 gateway endpoints), EKS (managed AL2023 node group, t3.small, 1–3 nodes; vpc-cni, coredns, kube-proxy and metrics-server as managed add-ons), Kinesis, DynamoDB (readings with TTL + consumer checkpoints), an SQS dead-letter queue, CloudWatch alarms, and IRSA roles — each service gets IAM permissions scoped to only what it needs instead of one shared node role. State lives in S3 with native locking (`terraform-bootstrap/` creates the bucket). ECR lives in its own Terraform directory with separate state, so the compute layer (VPC, EKS) can be destroyed and rebuilt every session without rebuilding container images each time.

Kubernetes manifests live in a separate repo, [iot-streaming-platform-manifests](https://github.com/heeyeon-yang/iot-streaming-platform-manifests), managed with Kustomize and deployed by ArgoCD rather than applied by hand, including namespace creation.

## Deployment

<p align="center">
  <img src="docs/iot_cicd_diagram.png" alt="Deployment Pipeline Diagram" width="60%">
</p>

Every PR runs `ci.yml`: ruff + pytest, Node tests, terraform fmt/validate/tflint, Checkov over Terraform, Dockerfiles and workflows, and an image build with a Trivy scan. A push to `main` that touches `services/**` triggers `build-and-deploy.yml`, which builds only the services that changed, blocks images with fixable HIGH/CRITICAL CVEs, and pushes immutable git-SHA tags to ECR (authenticating via OIDC, no long-lived AWS keys in GitHub) and bumps those services' image tags in the manifests repo. ArgoCD watches that repo and reconciles the cluster on every change, with prune and selfHeal on so the cluster can't silently drift from what's committed. Full writeup in `docs/05-cicd-design.md`.

## Why some things are built the way they are

**Checkpoints instead of LATEST.** v1 consumers started from `LATEST` and kept their position in memory, so anything that arrived while a pod restarted was skipped for good, and overlapping pods during a rolling restart double-alerted. v2 stores the last processed sequence number per consumer and shard in DynamoDB and resumes with `AFTER_SEQUENCE_NUMBER`. Consumers deploy with `Recreate` so two pods never read the same shard at once. No KCL: with one shard and one replica per consumer, lease coordination would be machinery without a job. The scaling path (more shards, then KCL-style leases or enhanced fan-out) is written down instead.

**Readings keyed by millisecond.** The range key was epoch seconds, so two readings from one device in the same second silently overwrote each other. It's epoch milliseconds now (same `N` type, no schema change), derived from the payload so a replay writes the same item.

**Field naming doesn't match between services, on purpose.** ingestion-api writes camelCase fields (`deviceId`, `sensorType`) with an ISO timestamp string to Kinesis, since that's the natural shape for a Node/Express service. DynamoDB's schema is snake_case (`device_id`, `sensor_type`) with an epoch-second numeric range key, since that's a more normal DynamoDB convention. stream-processor does the translation in `process_record()` rather than forcing one service's naming onto the other.

**Pod density, not CPU or memory, was the limit on t3.small.** The default VPC CNI caps a t3.small node at 11 pods, so ArgoCD's application-controller sat Pending with "Too many pods" while the node had CPU and RAM to spare. Rather than move to larger instances, I enabled VPC CNI prefix delegation, raised kubelet max-pods to 110 through the node group's user data, and ran ArgoCD as a core-install (no UI or API server) to leave slots for the services. All config, no added instance cost.

## Operations

- **Metrics:** every service exposes `/metrics` (ingest outcomes and latency, consumer outcomes, `MillisBehindLatest`, retries, last checkpoint). kube-prometheus-stack and a Grafana dashboard are deployed by ArgoCD from the manifests repo.
- **Alerts:** Prometheus rules for consumer lag, stalled checkpoints, DLQ activity, ingest error rate and latency; CloudWatch alarms (Kinesis iterator age, write throttling, DLQ depth) to SNS as a backstop that works even if the cluster is down.
- **Runbooks:** [docs/runbooks/](docs/runbooks/) — each alert links to one.
- **Tools:** `loadtest/ingest.js` (k6), `scripts/count-check.sh` (sent vs stored, for failure tests), `scripts/replay-dlq.py`.
- **Test plan:** [docs/07-validation-plan.md](docs/07-validation-plan.md) — load and failure scenarios, results recorded there.

## Limitations

- One Kinesis shard (1,000 records/s write cap) and one consumer replica per service. Consumers follow new shards automatically, but horizontal consumer scaling would need shard leases.
- Load and failure-test numbers are pending the next infrastructure session (plan and empty results table in `docs/07`).
- ArgoCD polls the manifests repo on its default interval instead of receiving a webhook (core-install has no API server to receive one), so a change lands a few minutes after the push.
- The Slack webhook secret is still created by hand with `kubectl`; External Secrets Operator + Secrets Manager is the next step.
- No ingress/load balancer: APIs are reached through `kubectl port-forward`.

## Stack

Terraform, AWS VPC/EKS/ECR/Kinesis/DynamoDB/SQS/CloudWatch/IRSA, Node.js (Express), Python, Docker, Kustomize, ArgoCD, Prometheus/Grafana, GitHub Actions (OIDC), Checkov, Trivy, k6, Slack webhooks.
