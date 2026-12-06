# Gateway endpoints are free and keep DynamoDB and S3 traffic (including ECR image
# layers, which ECR serves from S3) off the NAT gateway: less NAT data-processing
# cost, and the traffic never leaves the AWS network.
resource "aws_vpc_endpoint" "dynamodb" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${var.aws_region}.dynamodb"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = module.vpc.private_route_table_ids
}

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${var.aws_region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = module.vpc.private_route_table_ids
}

# Kinesis only has an Interface endpoint, which is billed per AZ-hour. At demo traffic
# that costs more than the NAT data it saves, so it's opt-in.
resource "aws_security_group" "vpce" {
  count       = var.enable_kinesis_interface_endpoint ? 1 : 0
  name        = "${var.project_name}-vpce"
  description = "HTTPS from inside the VPC to interface endpoints"
  vpc_id      = module.vpc.vpc_id

  ingress {
    description = "HTTPS from VPC"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }
}

resource "aws_vpc_endpoint" "kinesis" {
  count               = var.enable_kinesis_interface_endpoint ? 1 : 0
  vpc_id              = module.vpc.vpc_id
  service_name        = "com.amazonaws.${var.aws_region}.kinesis-streams"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = module.vpc.private_subnets
  security_group_ids  = [aws_security_group.vpce[0].id]
  private_dns_enabled = true
}
