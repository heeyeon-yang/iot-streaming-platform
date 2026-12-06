# 06. 신뢰성과 운영

1차 완성본은 "파이프라인이 끝까지 돈다"까지였다. 이 단계는 "멈추거나 망가졌을 때 데이터를 잃지 않고, 사람이 알아채고, 고칠 수 있다"를 목표로 했다.

## 1. 재시작하면 데이터가 사라지던 문제: 체크포인트

**문제.** 두 컨슈머는 시작할 때마다 `LATEST` 이터레이터를 새로 받았고, 위치는 메모리에만 있었다. 파드가 재시작하거나 CrashLoop에 빠진 동안 들어온 레코드는 다시 읽을 방법이 없었다. 배포(rollout)만 해도 그 사이 데이터가 빠졌다.

**해결.** `services/common/iot_common/consumer.py`
- 배치를 처리할 때마다 `(consumer_name, shard_id) → 마지막 sequence number`를 DynamoDB 체크포인트 테이블에 저장
- 시작할 때 체크포인트가 있으면 `AFTER_SEQUENCE_NUMBER`로 이어 읽기, 없을 때만 초기 위치 사용 (stream-processor는 `TRIM_HORIZON`, alerting-service는 오래된 알림이 의미 없어서 `LATEST`)
- 배포 전략을 `Recreate`로 바꿔 같은 샤드를 두 파드가 동시에 읽는 구간을 없앰 (예전 중복 알림의 원인)

**전달 보장.** at-least-once. 처리 후 체크포인트 저장 전에 죽으면 그 배치를 한 번 더 처리한다. 그래서 핸들러는 멱등이어야 한다.
- stream-processor: 키가 payload에서 결정되므로 같은 레코드를 다시 써도 같은 아이템 (PutItem 멱등)
- alerting-service: sequence number dedup 창 유지. 크래시를 넘어서는 중복 알림 1회는 허용 (놓치는 것보다 낫다)

## 2. 같은 초에 들어온 데이터가 덮어써지던 문제

range key가 epoch **초**라서 같은 디바이스가 1초에 두 번 보내면 두 번째 PutItem이 첫 번째를 덮어썼다. 에러 없이 조용히 사라지는 유형이다. epoch **밀리초**로 바꿨다. 테이블 스키마(N 타입)는 그대로다.

## 3. 처리 못 하는 레코드: 재시도와 DLQ

- 핸들러 실패: 지수 백오프 + jitter로 3회 재시도, 그래도 실패하면 SQS DLQ로 보내고 다음 레코드로 진행. 한 건 때문에 샤드 전체가 막히지 않고, 그 한 건도 버려지지 않는다.
- AWS 스로틀링(`ProvisionedThroughputExceeded` 등): 백오프 후 재시도
- `ExpiredIteratorException`: 마지막 체크포인트에서 이터레이터 재생성
- 리샤딩: 60초마다 샤드 목록을 갱신해서 새 샤드를 자동으로 추적, 다 읽은 부모 샤드는 제외
- Slack 전송 실패: 예전엔 print 하고 삼켜서 Slack 장애 동안 알림이 조용히 사라졌다. 이제 예외를 올려서 재시도 → DLQ 경로를 탄다.

DLQ 확인/재처리: `scripts/replay-dlq.py`, 대응 절차: `docs/runbooks/dlq.md`

## 4. 정상 종료 (Graceful shutdown)

- Python 컨슈머: SIGTERM을 받으면 현재 배치를 끝내고 체크포인트를 쓰고 종료
- Node API: SIGTERM을 받으면 `/ready`가 503으로 바뀌고, 엔드포인트에서 빠질 시간(5초)을 준 뒤 진행 중 요청을 마치고 종료. liveness(`/health`)와 readiness(`/ready`)를 분리한 이유.

## 5. 쿠버네티스 운영 기본기 (매니페스트 레포)

| 항목 | 내용 |
|---|---|
| Probe | 만들어 두고 연결이 안 돼 있던 `/health`를 liveness/readiness에 연결. 컨슈머의 `/health`는 폴링 루프 heartbeat가 60초 끊기면 503 → 멈춘 컨슈머를 kubelet이 재시작 |
| 보안 | non-root(UID 10001), read-only root FS, capability 전부 drop, seccomp RuntimeDefault, SA 토큰 자동 마운트 off (IRSA 토큰은 별도로 주입됨) |
| HPA | HTTP API 두 개만 CPU 70% 기준 2~5 / 2~4. 컨슈머는 샤드 수에 묶여 있어서 CPU로 스케일하지 않음 |
| PDB | 노드 drain, 노드 그룹 업그레이드 중에도 API 최소 1개 유지 |
| NetworkPolicy | default deny 후 DNS + 443 egress, 각 서비스 포트 ingress만 허용 |
| 리소스 | CPU limit은 일부러 제거 (노드에 CPU가 남아도 throttling 걸림), memory limit 유지 |
| ArgoCD | 수동으로 만들던 AppProject를 선언형으로, 범위를 이 레포·이 네임스페이스로 제한 |

## 6. 관측성

- 서비스별 Prometheus 메트릭: 수집 건수(accepted/rejected/failed), 요청 지연 히스토그램, 컨슈머 처리 결과(ok/duplicate/malformed/dlq), `MillisBehindLatest`(lag), 재시도 사유, 마지막 체크포인트 시각
- kube-prometheus-stack을 ArgoCD Application으로 배포, PodMonitor로 수집
- 알림 규칙: 컨슈머 lag > 60s, 체크포인트 5분 정지, DLQ 발생, 수집 실패율 > 5%, p95 > 500ms, 재시작 반복
- 클러스터 밖 알람(CloudWatch → SNS): Kinesis IteratorAge, 쓰기 스로틀링, DLQ 비어있지 않음. 클러스터 안 모니터링이 죽어도 동작
- 각 알림에 런북 링크: `docs/runbooks/`
- 로그는 JSON 구조화 (`kubectl logs | jq`로 필터 가능)

## 7. IaC 정리

| 변경 | 이유 |
|---|---|
| S3 원격 state + S3 native lock (`terraform-bootstrap/`) | 로컬 state는 노트북 한 대에만 있고, 동시 apply를 막을 장치가 없었음 |
| VPC CNI prefix delegation, network policy를 EKS add-on 설정으로 | 예전엔 `kubectl set env`로 손으로 바꿔서 클러스터 재생성 때마다 사라짐 |
| 노드 user data 제거, AL2023 명시 | 1.33+ 노드는 AL2023(nodeadm)만 지원돼서 `/etc/eks/bootstrap.sh`를 덮어쓰던 스크립트는 실제로 실행되지 않았음. add-on이 노드보다 먼저 설정되면 관리형 노드 그룹이 max-pods를 알아서 계산 |
| metrics-server add-on | HPA 동작 조건 |
| DynamoDB·S3 Gateway Endpoint | 무료. DynamoDB 트래픽과 ECR 이미지 레이어(S3)가 NAT를 안 거침 → NAT 데이터 처리 비용 절감 |
| EKS API 접근 CIDR 변수화, 감사 로그 | `0.0.0.0/0` 대신 본인 IP로 제한 가능, 누가 클러스터를 건드렸는지 기록 |
| IRSA 4개 역할을 `for_each`로 통합 + `moved` 블록 | 중복 제거. 역할 이름 유지라 기존 ServiceAccount 어노테이션 그대로 동작 |
| ECR 태그 immutable, `latest` 제거 | 태그 = git SHA = 항상 같은 이미지. 어떤 빌드가 떠 있는지 추적 가능 |
| `default_tags`, 데이터 TTL 30일 | 비용 추적, 스토리지 무한 증가 방지 |

## 8. CI

PR마다: ruff + pytest, node test, terraform fmt/validate/tflint, Checkov(Terraform·Dockerfile·Actions), 이미지 빌드 + Trivy 스캔.
main 머지 후: 변경된 서비스만 빌드(`common/` 변경 시 Python 둘 다), Trivy 게이트 통과한 이미지만 ECR push, 해당 서비스 태그만 매니페스트 레포에 커밋.
