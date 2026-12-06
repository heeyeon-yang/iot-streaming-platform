// ingestion-api: devices POST readings here; they're validated and written to Kinesis.
// app.js builds the Express app with injected clients so tests can run it without AWS.
const express = require('express');
const { PutRecordCommand, PutRecordsCommand } = require('@aws-sdk/client-kinesis');
const client = require('prom-client');

const MAX_BATCH = 500; // PutRecords hard limit

function validateReading(r) {
  if (!r || typeof r !== 'object') return 'reading must be an object';
  if (typeof r.deviceId !== 'string' || r.deviceId.length === 0 || r.deviceId.length > 128) {
    return 'deviceId must be a non-empty string (max 128 chars)';
  }
  if (typeof r.sensorType !== 'string' || r.sensorType.length === 0 || r.sensorType.length > 64) {
    return 'sensorType must be a non-empty string (max 64 chars)';
  }
  if (typeof r.value !== 'number' || !Number.isFinite(r.value)) return 'value must be a finite number';
  if (r.timestamp !== undefined && Number.isNaN(Date.parse(r.timestamp))) return 'timestamp must be ISO 8601';
  return null;
}

function toRecord(r) {
  const body = {
    deviceId: r.deviceId,
    sensorType: r.sensorType,
    value: r.value,
    timestamp: r.timestamp || new Date().toISOString(),
  };
  // deviceId as partition key keeps each device's readings ordered within one shard.
  return { Data: Buffer.from(JSON.stringify(body)), PartitionKey: r.deviceId };
}

function createApp({ kinesis, streamName, registry = new client.Registry(), log = console }) {
  client.collectDefaultMetrics({ register: registry });
  const ingested = new client.Counter({
    name: 'iot_ingest_records_total',
    help: 'Readings received, by outcome',
    labelNames: ['result'], // accepted | rejected | failed
    registers: [registry],
  });
  const latency = new client.Histogram({
    name: 'iot_ingest_request_duration_seconds',
    help: 'Ingest request latency, including the Kinesis write',
    labelNames: ['route', 'status'],
    buckets: [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5],
    registers: [registry],
  });

  const state = { shuttingDown: false };
  const app = express();
  app.disable('x-powered-by');
  app.use(express.json({ limit: '256kb' }));

  // Liveness: the process is up. Readiness: it should receive traffic.
  // Readiness flips to 503 on SIGTERM so the Service stops routing here before the pod exits.
  app.get('/health', (req, res) => res.json({ status: 'ok' }));
  app.get('/ready', (req, res) =>
    state.shuttingDown ? res.status(503).json({ status: 'shutting down' }) : res.json({ status: 'ready' })
  );
  app.get('/metrics', async (req, res) => {
    res.set('Content-Type', registry.contentType);
    res.end(await registry.metrics());
  });

  app.post('/ingest', async (req, res) => {
    const end = latency.startTimer({ route: '/ingest' });
    const error = validateReading(req.body);
    if (error) {
      ingested.inc({ result: 'rejected' });
      end({ status: 400 });
      return res.status(400).json({ error });
    }
    try {
      await kinesis.send(new PutRecordCommand({ StreamName: streamName, ...toRecord(req.body) }));
      ingested.inc({ result: 'accepted' });
      end({ status: 202 });
      return res.status(202).json({ status: 'accepted' });
    } catch (err) {
      ingested.inc({ result: 'failed' });
      log.error(JSON.stringify({ level: 'ERROR', msg: 'kinesis write failed', error: err.name, detail: err.message }));
      end({ status: 502 });
      return res.status(502).json({ error: 'failed to forward record' });
    }
  });

  // Batch endpoint for gateways and load tests: up to 500 readings in one PutRecords call.
  // PutRecords can partially fail (e.g. one shard throttled); failed entries are retried once,
  // and whatever still fails is reported back by index so the caller can resend just those.
  app.post('/ingest/batch', async (req, res) => {
    const end = latency.startTimer({ route: '/ingest/batch' });
    const readings = req.body && req.body.readings;
    if (!Array.isArray(readings) || readings.length === 0 || readings.length > MAX_BATCH) {
      end({ status: 400 });
      return res.status(400).json({ error: `readings must be an array of 1-${MAX_BATCH} items` });
    }
    const invalid = readings.map((r, i) => [i, validateReading(r)]).filter(([, e]) => e);
    if (invalid.length) {
      ingested.inc({ result: 'rejected' }, readings.length);
      end({ status: 400 });
      return res.status(400).json({ error: 'invalid readings', details: invalid.slice(0, 10) });
    }

    let pending = readings.map((r, i) => ({ index: i, entry: toRecord(r) }));
    try {
      for (let attempt = 0; attempt < 2 && pending.length; attempt++) {
        const out = await kinesis.send(
          new PutRecordsCommand({ StreamName: streamName, Records: pending.map((p) => p.entry) })
        );
        if (!out.FailedRecordCount) {
          pending = [];
          break;
        }
        pending = pending.filter((_, i) => out.Records[i].ErrorCode);
        if (pending.length) await new Promise((r) => setTimeout(r, 100 * (attempt + 1)));
      }
    } catch (err) {
      ingested.inc({ result: 'failed' }, readings.length);
      log.error(JSON.stringify({ level: 'ERROR', msg: 'kinesis batch write failed', error: err.name }));
      end({ status: 502 });
      return res.status(502).json({ error: 'failed to forward records' });
    }

    const failed = pending.map((p) => p.index);
    ingested.inc({ result: 'accepted' }, readings.length - failed.length);
    if (failed.length) ingested.inc({ result: 'failed' }, failed.length);
    const status = failed.length ? 207 : 202;
    end({ status });
    return res.status(status).json({ accepted: readings.length - failed.length, failedIndexes: failed });
  });

  return { app, state };
}

module.exports = { createApp, validateReading };
