const test = require('node:test');
const assert = require('node:assert');
const { createApp } = require('../app');

async function withServer(kinesis, fn) {
  const { app, state } = createApp({ kinesis, streamName: 's', log: { error() {} } });
  const server = app.listen(0);
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    await fn(base, state);
  } finally {
    server.close();
  }
}

const post = (url, body) =>
  fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

const ok = { deviceId: 'd1', sensorType: 'temperature', value: 21 };

test('accepts a valid reading and partitions by deviceId', async () => {
  const sent = [];
  await withServer({ send: async (c) => sent.push(c.input) }, async (base) => {
    const res = await post(`${base}/ingest`, ok);
    assert.strictEqual(res.status, 202);
  });
  assert.strictEqual(sent[0].PartitionKey, 'd1');
  assert.ok(JSON.parse(sent[0].Data).timestamp);
});

test('rejects invalid readings with 400', async () => {
  await withServer({ send: async () => assert.fail('should not write') }, async (base) => {
    for (const bad of [{}, { ...ok, value: 'hot' }, { ...ok, deviceId: '' }, { ...ok, timestamp: 'nope' }]) {
      assert.strictEqual((await post(`${base}/ingest`, bad)).status, 400);
    }
  });
});

test('returns 502 when Kinesis fails', async () => {
  await withServer({ send: async () => { throw new Error('throttled'); } }, async (base) => {
    assert.strictEqual((await post(`${base}/ingest`, ok)).status, 502);
  });
});

test('batch retries only the failed entries and reports leftovers', async () => {
  const calls = [];
  const kinesis = {
    send: async (c) => {
      calls.push(c.input.Records.length);
      if (calls.length === 1) {
        return { FailedRecordCount: 1, Records: [{}, { ErrorCode: 'ProvisionedThroughputExceededException' }, {}] };
      }
      return { FailedRecordCount: 0, Records: [{}] };
    },
  };
  await withServer(kinesis, async (base) => {
    const res = await post(`${base}/ingest/batch`, { readings: [ok, ok, ok] });
    assert.strictEqual(res.status, 202);
    assert.deepStrictEqual(await res.json(), { accepted: 3, failedIndexes: [] });
  });
  assert.deepStrictEqual(calls, [3, 1]);
});

test('readiness fails once shutdown starts, liveness stays up', async () => {
  await withServer({ send: async () => ({}) }, async (base, state) => {
    assert.strictEqual((await fetch(`${base}/ready`)).status, 200);
    state.shuttingDown = true;
    assert.strictEqual((await fetch(`${base}/ready`)).status, 503);
    assert.strictEqual((await fetch(`${base}/health`)).status, 200);
  });
});

test('exposes Prometheus metrics', async () => {
  await withServer({ send: async () => ({}) }, async (base) => {
    await post(`${base}/ingest`, ok);
    const text = await (await fetch(`${base}/metrics`)).text();
    assert.match(text, /iot_ingest_records_total\{result="accepted"\} 1/);
  });
});
