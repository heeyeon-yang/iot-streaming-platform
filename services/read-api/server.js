const { DynamoDBClient } = require('@aws-sdk/client-dynamodb');
const { DynamoDBDocumentClient } = require('@aws-sdk/lib-dynamodb');
const { createApp } = require('./app');

const PORT = process.env.PORT || 3001;
const AWS_REGION = process.env.AWS_REGION || 'ap-northeast-2';
const TABLE_NAME = process.env.DYNAMODB_TABLE_NAME || 'sensor-readings';
const DRAIN_SECONDS = Number(process.env.DRAIN_SECONDS || 5);

const docClient = DynamoDBDocumentClient.from(new DynamoDBClient({ region: AWS_REGION, maxAttempts: 3 }));
const { app, state } = createApp({ docClient, tableName: TABLE_NAME });

const server = app.listen(PORT, () => {
  console.log(JSON.stringify({ level: 'INFO', msg: 'read-api listening', port: Number(PORT) }));
});

process.on('SIGTERM', () => {
  state.shuttingDown = true;
  console.log(JSON.stringify({ level: 'INFO', msg: 'SIGTERM received, draining', drainSeconds: DRAIN_SECONDS }));
  setTimeout(() => server.close(() => process.exit(0)), DRAIN_SECONDS * 1000);
});
