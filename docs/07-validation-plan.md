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
| 에러 없이 처리한 최대 rps | |
| 그때 p95 / p99 지연 | |
| 첫 병목 (API CPU / HPA 반응 / 샤드 스로틀링) | |
| HPA가 스케일아웃하는 데 걸린 시간 | |
| 컨슈머 최대 lag와 회복 시간 | |
| 샤드 2개로 늘린 뒤 최대 rps | |

## B. 장애 주입 (`scripts/count-check.sh`로 보낸 건수 = 저장 건수 확인)
| 시나리오 | 방법 | 기대 | 결과 |
|---|---|---|---|
| 컨슈머 강제 종료 | 전송 중 `kubectl delete pod -l app=stream-processor --grace-period=0 --force` | 유실 0, 재시작 후 체크포인트에서 이어 읽음 | |
| 컨슈머 배포 | 전송 중 `kubectl rollout restart deploy/stream-processor` | 유실 0, 중복 알림 0 | |
| 노드 drain | `kubectl drain <node> --ignore-daemonsets --delete-emptydir-data` | API 요청 실패 0 (PDB + readiness), 유실 0 | |
| Slack 장애 | `alerting-secrets` webhook을 잘못된 URL로 | 재시도 → DLQ 적재 → 알람 발생 → 고친 뒤 replay로 복구 | |
| 장시간 중단 | stream-processor `replicas=0` 10분 후 복구 | 10분치 lag가 쌓였다가 따라잡음, 유실 0 | |
| 권한 오류 | read-api IRSA 정책에서 Query 제거 후 apply | 500 응답, 로그에 AccessDenied, 런북대로 원인 파악 | |

## C. 비용 (대략, 서울 리전 시간당)
EKS 컨트롤 플레인 + NAT Gateway + t3.small 2대 + Kinesis 샤드 1개 기준 시간당 약 0.25 USD 안팎. 반나절 세션이면 몇 천 원 수준. 끝나면 `terraform destroy` (ECR·state 버킷은 유지).
