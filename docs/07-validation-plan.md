# 07. 검증 계획 (부하 / 장애)

코드 리뷰만으로는 "유실 0건", "몇 rps까지 버틴다"를 말할 수 없어서, 인프라를 띄워 직접 측정한다. 한 세션에 몰아서 하고 바로 destroy.

> 결과 칸은 실제 측정 후 채운다. 숫자 없이 추정치를 적지 않는다.

## 준비
```bash
cd terraform && terraform apply                       # node_desired_size=2
kubectl apply -f <manifests-repo>/argocd/            # 앱 + 모니터링
kubectl -n iot-streaming port-forward svc/ingestion-api 3000:80 &
kubectl -n monitoring port-forward svc/monitoring-grafana 3001:80 &
```

## A. 부하 테스트 (`loadtest/ingest.js`, k6)
| 측정 | 결과 |
|---|---|
| 에러 없이 처리한 최대 rps | API 수락 기준 최대 약 **227 rps** (1분 평균), 11분 평균 161 rps, 실패율 0.07% (81 / 106,601). 1,200 rps 램프 중 응답이 느려져 k6가 VU 부족으로 274,398건을 보내지 못함 |
| 그때 p95 / p99 지연 | k6 기준 p95 **5.35s** / p99 **10.13s** (기준 300ms / 1s 미달). 서버 측 히스토그램 p95 최대 2.5s |
| 첫 병목 (API CPU / HPA 반응 / 샤드 스로틀링) | **노드 CPU**. 2차 실행에서 t3.small 2대 모두 2.0 core(100%) 포화. Kinesis `WriteProvisionedThroughputExceeded` 0건 (최대 IncomingRecords 12,073/분 ≈ 201/s, 샤드 한도의 약 20%). 1차 실행에서는 HPA가 늘린 새 파드 3개가 CPU 4~60m로 거의 놀았음: k6 keep-alive 연결이 스케일아웃 전 파드 2개에 고정. `--no-connection-reuse`로 다시 돌리자 5개 파드에 400~600m씩 고르게 분산됐지만 처리량은 그대로(노드 포화). 노드 오토스케일링 없이 파드만 늘리면 처리량이 오르지 않음 |
| HPA가 스케일아웃하는 데 걸린 시간 | 부하 시작 후 약 **30~40초**에 2→5(maxReplicas) 결정, 15초 안에 5개 Running. 단, 처음엔 metrics-server 포트(10251)가 노드 SG에 막혀 HPA가 `cpu: <unknown>` → `terraform/eks.tf`에 SG 규칙 추가로 수정 |
| 컨슈머 최대 lag와 회복 시간 | stream-processor 최대 **187초**, 부하 종료 후 약 3분 만에 0으로 회복. 처리 상한 약 115~185 records/s로 수신보다 느려 lag 누적. alerting-service는 Slack webhook이 더미 URL이라 재시도로 느려져 lag 653초까지 증가 (아래 Slack 장애 참고) |
| 샤드 2개로 늘린 뒤 최대 rps | 미실시. 샤드 사용률이 약 20%라 샤드는 병목이 아니었음 |

## B. 장애 주입 (`scripts/count-check.sh`로 보낸 건수 = 저장 건수 확인)
| 시나리오 | 방법 | 기대 | 결과 |
|---|---|---|---|
| 컨슈머 강제 종료 | 전송 중 `kubectl delete pod -l app=stream-processor --grace-period=0 --force` | 유실 0, 재시작 후 체크포인트에서 이어 읽음 | **통과**. 600건 전송 중 강제 삭제 → 600 / 600 저장. 새 파드가 5초 안에 체크포인트(`resume_from=<sequence>`)에서 재개 |
| 컨슈머 배포 | 전송 중 `kubectl rollout restart deploy/stream-processor` | 유실 0, 중복 알림 0 | 유실 0 **통과** (300 / 300, rollout 5초). 중복 알림 수는 측정 안 함 |
| 노드 drain | `kubectl drain <node> --ignore-daemonsets --delete-emptydir-data` | API 요청 실패 0 (PDB + readiness), 유실 0 | 미실시 (시간 부족) |
| Slack 장애 | `alerting-secrets` webhook을 잘못된 URL로 | 재시도 → DLQ 적재 → 알람 발생 → 고친 뒤 replay로 복구 | 부분 확인. 세션 내내 더미 URL이라 재시도(`handler_error` 약 1~2/s) 후 DLQ 1,513건 적재, CloudWatch `iot-streaming-dlq-not-empty` ALARM + Prometheus `RecordsDeadLettered` firing. 실제 webhook으로 고친 뒤 replay는 미실시 |
| 장시간 중단 | stream-processor `replicas=0` 10분 후 복구 | 10분치 lag가 쌓였다가 따라잡음, 유실 0 | 미실시 (시간 부족) |
| 권한 오류 | read-api IRSA 정책에서 Query 제거 후 apply | 500 응답, 로그에 AccessDenied, 런북대로 원인 파악 | 미실시 (시간 부족) |

### 측정 환경 / 메모 (2026-12-06)
- t3.small ON_DEMAND 2대, Kinesis 샤드 1, 이미지 `ea8904f`. k6는 로컬 port-forward(단일 파드 터널이라 부하 테스트에 부적합)가 아니라 클러스터 안 Job(`BASE_URL=http://ingestion-api.iot-streaming.svc.cluster.local`)으로 실행.
- 1차: 원래 `loadtest/ingest.js` (11분). 2차: 램프를 5.5분으로 줄이고 `--no-connection-reuse` (38,801건, 실패 0, 평균 116 rps, p95 12.3s).
- 다음 개선 후보: 노드 오토스케일링(Karpenter/Cluster Autoscaler) 또는 더 큰 노드, stream-processor 처리량 향상(배치 쓰기), 장기 연결 클라이언트와 HPA의 상호작용 고려.

## C. 비용 (대략, 서울 리전 시간당)
EKS 컨트롤 플레인 + NAT Gateway + t3.small 2대 + Kinesis 샤드 1개 기준 시간당 약 0.25 USD 안팎. 반나절 세션이면 몇 천 원 수준. 끝나면 `terraform destroy` (ECR·state 버킷은 유지).
