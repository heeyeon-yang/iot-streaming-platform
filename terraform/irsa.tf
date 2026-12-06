locals {
  k8s_namespace = "iot-streaming"
  oidc_issuer   = replace(module.eks.cluster_oidc_issuer_url, "https://", "")

  kinesis_read_actions = [
    "kinesis:GetRecords",
    "kinesis:GetShardIterator",
    "kinesis:DescribeStream",
    "kinesis:DescribeStreamSummary",
    "kinesis:ListShards",
  ]

  checkpoint_statement = {
    Effect   = "Allow"
    Action   = ["dynamodb:GetItem", "dynamodb:PutItem"]
    Resource = aws_dynamodb_table.checkpoints.arn
  }

  dlq_statement = {
    Effect   = "Allow"
    Action   = ["sqs:SendMessage", "sqs:GetQueueUrl"]
    Resource = aws_sqs_queue.dlq.arn
  }

  # One IAM role per Kubernetes service account, each with only what that service does.
  # Kinesis server-side encryption uses the AWS-managed key, which needs no extra KMS grants.
  irsa_roles = {
    "ingestion-api" = [
      {
        Effect   = "Allow"
        Action   = ["kinesis:PutRecord", "kinesis:PutRecords"]
        Resource = aws_kinesis_stream.sensor_data.arn
      },
    ]
    "stream-processor" = [
      {
        Effect   = "Allow"
        Action   = local.kinesis_read_actions
        Resource = aws_kinesis_stream.sensor_data.arn
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem", "dynamodb:BatchWriteItem"]
        Resource = aws_dynamodb_table.sensor_readings.arn
      },
      local.checkpoint_statement,
      local.dlq_statement,
    ]
    "alerting-service" = [
      {
        Effect   = "Allow"
        Action   = local.kinesis_read_actions
        Resource = aws_kinesis_stream.sensor_data.arn
      },
      local.checkpoint_statement,
      local.dlq_statement,
    ]
    "read-api" = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:Query"]
        Resource = aws_dynamodb_table.sensor_readings.arn
      },
    ]
  }
}

# Trust policy: only pods running as this exact service account in our namespace
# can assume the role. This is what makes IRSA safe.
data "aws_iam_policy_document" "irsa_assume_role" {
  for_each = local.irsa_roles

  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [module.eks.oidc_provider_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_issuer}:sub"
      values   = ["system:serviceaccount:${local.k8s_namespace}:${each.key}"]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_issuer}:aud"
      values   = ["sts.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "irsa" {
  for_each           = local.irsa_roles
  name               = "${var.project_name}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.irsa_assume_role[each.key].json
}

resource "aws_iam_role_policy" "irsa" {
  for_each = local.irsa_roles
  name     = "least-privilege"
  role     = aws_iam_role.irsa[each.key].id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = each.value
  })
}

# Role names are unchanged from the per-service resources this replaced, so the
# ServiceAccount annotations in the manifests repo still match. The moved blocks
# let an existing state adopt the new addresses without destroying the roles.
moved {
  from = aws_iam_role.ingestion_api
  to   = aws_iam_role.irsa["ingestion-api"]
}
moved {
  from = aws_iam_role.stream_processor
  to   = aws_iam_role.irsa["stream-processor"]
}
moved {
  from = aws_iam_role.alerting_service
  to   = aws_iam_role.irsa["alerting-service"]
}
moved {
  from = aws_iam_role.read_api
  to   = aws_iam_role.irsa["read-api"]
}

output "irsa_role_arns" {
  value = { for name, role in aws_iam_role.irsa : name => role.arn }
}
