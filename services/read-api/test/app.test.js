const test = require('node:test');
const assert = require('node:assert');
const { createApp } = require('../app');

async function withServer(docClient, fn) {
  const { app } = createApp({ docClient, tableName: 't', log: { error() {} } });
  const server = app.listen(0);
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    await fn(base);
  } finally {
    server.close();
  }
}

test('queries by partition key with a time range, newest first', async () => {
  const inputs = [];
  const doc = { send: async (c) => (inputs.push(c.input), { Items: [{ device_id: 'd1' }] }) };
  await withServer(doc, async (base) => {
    const res = await fetch(`${base}/devices/d1/readings?since=1000&until=2000&limit=5`);
    assert.strictEqual(res.status, 200);
    assert.strictEqual((await res.json()).count, 1);
  });
  assert.strictEqual(inputs[0].KeyConditionExpression, 'device_id = :d AND #ts BETWEEN :s AND :u');
  assert.strictEqual(inputs[0].Limit, 5);
  assert.strictEqual(inputs[0].ScanIndexForward, false);
});

test('paginates with an opaque cursor', async () => {
  const lek = { device_id: 'd1', timestamp: 123 };
  const inputs = [];
  const doc = { send: async (c) => (inputs.push(c.input), { Items: [], LastEvaluatedKey: lek }) };
  await withServer(doc, async (base) => {
    const { nextCursor } = await (await fetch(`${base}/devices/d1/readings`)).json();
    await fetch(`${base}/devices/d1/readings?cursor=${nextCursor}`);
  });
  assert.deepStrictEqual(inputs[1].ExclusiveStartKey, lek);
});

test('caps limit and rejects bad input', async () => {
  const inputs = [];
  const doc = { send: async (c) => (inputs.push(c.input), { Items: [] }) };
  await withServer(doc, async (base) => {
    await fetch(`${base}/devices/d1/readings?limit=100000`);
    assert.strictEqual((await fetch(`${base}/devices/d1/readings?since=abc`)).status, 400);
    assert.strictEqual((await fetch(`${base}/devices/d1/readings?cursor=%%%`)).status, 400);
  });
  assert.strictEqual(inputs[0].Limit, 500);
});

test('legacy /readings requires deviceId and never scans', async () => {
  const doc = { send: async () => assert.fail('no scan allowed') };
  await withServer(doc, async (base) => {
    assert.strictEqual((await fetch(`${base}/readings`)).status, 400);
    const res = await fetch(`${base}/readings?deviceId=d1&limit=3`, { redirect: 'manual' });
    assert.strictEqual(res.status, 307);
    assert.strictEqual(res.headers.get('location'), '/devices/d1/readings?limit=3');
  });
});
