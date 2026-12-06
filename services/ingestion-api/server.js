const { KinesisClient } = require('@aws-sdk/client-kinesis');
const { createApp } = require('./app');

const PORT = process.env.PORT || 3000;
const STREAM_NAME = process.env.KINESIS_STREAM_NAME || 'iot-sensor-data';
const AWS_REGION = process.env.AWS_REGION || 'ap-northeast-2';
// Time between SIGTERM and closing the listener, so kube-proxy/endpoints drop this pod first.
const DRAIN_SECONDS = Number(process.env.DRAIN_SECONDS || 5);

const kinesis = new KinesisClient({ region: AWS_REGION, maxAttempts: 3 });
const { app, state } = createApp({ kinesis, streamName: STREAM_NAME });

const server = app.listen(PORT, () => {
  console.log(JSON.stringify({ level: 'INFO', msg: 'ingestion-api listening', port: Number(PORT) }));
});

// Graceful shutdown: fail readiness, wait for endpoints to update, finish in-flight requests, exit.
process.on('SIGTERM', () => {
  state.shuttingDown = true;
  console.log(JSON.stringify({ level: 'INFO', msg: 'SIGTERM received, draining', drainSeconds: DRAIN_SECONDS }));
  setTimeout(() => server.close(() => process.exit(0)), DRAIN_SECONDS * 1000);
});
