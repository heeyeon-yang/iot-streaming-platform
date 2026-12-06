// k6 load test for ingestion-api.
//   kubectl port-forward -n iot-streaming svc/ingestion-api 3000:80
//   k6 run -e BASE_URL=http://localhost:3000 loadtest/ingest.js
//
// Ramps single-reading POSTs up to the point where one Kinesis shard
// (1,000 records/s) should start throttling, so the results show where the
// bottleneck actually is: the API pods, the HPA, or the shard.
import http from 'k6/http';
import { check } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://localhost:3000';
const DEVICES = 50;

export const options = {
  scenarios: {
    ramp: {
      executor: 'ramping-arrival-rate',
      startRate: 50,
      timeUnit: '1s',
      preAllocatedVUs: 50,
      maxVUs: 400,
      stages: [
        { target: 200, duration: '2m' },
        { target: 500, duration: '3m' },
        { target: 1000, duration: '3m' },
        { target: 1200, duration: '2m' }, // past one shard's write limit on purpose
        { target: 0, duration: '1m' },
      ],
    },
  },
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<300', 'p(99)<1000'],
  },
};

export default function () {
  const temperature = Math.random() < 0.01 ? 85 : 15 + Math.random() * 15; // ~1% breach alerts
  const body = JSON.stringify({
    deviceId: `device-${String(Math.floor(Math.random() * DEVICES)).padStart(3, '0')}`,
    sensorType: 'temperature',
    value: Math.round(temperature * 10) / 10,
  });
  const res = http.post(`${BASE_URL}/ingest`, body, { headers: { 'Content-Type': 'application/json' } });
  check(res, { accepted: (r) => r.status === 202 });
}
