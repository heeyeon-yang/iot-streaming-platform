// read-api: read-only HTTP access to sensor readings in DynamoDB.
const express = require('express');
const { QueryCommand } = require('@aws-sdk/lib-dynamodb');
const client = require('prom-client');

const MAX_LIMIT = 500;

function createApp({ docClient, tableName, registry = new client.Registry(), log = console }) {
  client.collectDefaultMetrics({ register: registry });
  const latency = new client.Histogram({
    name: 'iot_read_request_duration_seconds',
    help: 'read-api request latency',
    labelNames: ['route', 'status'],
    buckets: [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5],
    registers: [registry],
  });

  const state = { shuttingDown: false };
  const app = express();
  app.disable('x-powered-by');

  app.get('/health', (req, res) => res.json({ status: 'ok' }));
  app.get('/ready', (req, res) =>
    state.shuttingDown ? res.status(503).json({ status: 'shutting down' }) : res.json({ status: 'ready' })
  );
  app.get('/metrics', async (req, res) => {
    res.set('Content-Type', registry.contentType);
    res.end(await registry.metrics());
  });

  // GET /devices/:deviceId/readings?since=<epoch ms>&until=<epoch ms>&limit=100&cursor=...
  // Always a Query on the partition key: cost and latency stay flat as the table grows.
  // (The old /readings without deviceId did a full-table Scan, which reads and bills every item.)
  app.get('/devices/:deviceId/readings', async (req, res) => {
    const end = latency.startTimer({ route: '/devices/:deviceId/readings' });
    const limit = Math.min(Number(req.query.limit) || 100, MAX_LIMIT);
    const since = req.query.since !== undefined ? Number(req.query.since) : undefined;
    const until = req.query.until !== undefined ? Number(req.query.until) : undefined;
    if ([since, until].some((v) => v !== undefined && !Number.isFinite(v))) {
      end({ status: 400 });
      return res.status(400).json({ error: 'since/until must be epoch milliseconds' });
    }

    const names = { '#ts': 'timestamp' };
    const values = { ':d': req.params.deviceId };
    let keyCond = 'device_id = :d';
    if (since !== undefined && until !== undefined) {
      keyCond += ' AND #ts BETWEEN :s AND :u';
      Object.assign(values, { ':s': since, ':u': until });
    } else if (since !== undefined) {
      keyCond += ' AND #ts >= :s';
      values[':s'] = since;
    } else if (until !== undefined) {
      keyCond += ' AND #ts <= :u';
      values[':u'] = until;
    }

    let startKey;
    if (req.query.cursor) {
      try {
        startKey = JSON.parse(Buffer.from(String(req.query.cursor), 'base64url').toString());
      } catch {
        end({ status: 400 });
        return res.status(400).json({ error: 'invalid cursor' });
      }
    }

    try {
      const out = await docClient.send(
        new QueryCommand({
          TableName: tableName,
          KeyConditionExpression: keyCond,
          ...(since !== undefined || until !== undefined ? { ExpressionAttributeNames: names } : {}),
          ExpressionAttributeValues: values,
          ScanIndexForward: false,
          Limit: limit,
          ExclusiveStartKey: startKey,
        })
      );
      const cursor = out.LastEvaluatedKey
        ? Buffer.from(JSON.stringify(out.LastEvaluatedKey)).toString('base64url')
        : null;
      end({ status: 200 });
      return res.json({ count: out.Items.length, readings: out.Items, nextCursor: cursor });
    } catch (err) {
      log.error(JSON.stringify({ level: 'ERROR', msg: 'dynamodb query failed', error: err.name }));
      end({ status: 500 });
      return res.status(500).json({ error: 'failed to fetch readings' });
    }
  });

  // Backwards-compatible alias for the original endpoint, now requiring deviceId.
  app.get('/readings', (req, res) => {
    if (!req.query.deviceId) {
      return res.status(400).json({ error: 'deviceId is required (use /devices/:deviceId/readings)' });
    }
    const qs = new URLSearchParams({ ...req.query });
    qs.delete('deviceId');
    const suffix = qs.toString() ? `?${qs}` : '';
    return res.redirect(307, `/devices/${encodeURIComponent(req.query.deviceId)}/readings${suffix}`);
  });

  return { app, state };
}

module.exports = { createApp };
