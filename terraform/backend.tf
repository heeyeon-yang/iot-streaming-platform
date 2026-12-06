# Remote state in S3 with native S3 locking (Terraform >= 1.10, no DynamoDB lock table needed).
# Local state meant one laptop held the only copy, and nothing stopped two applies at once.
#
# The bucket is created once by ../terraform-bootstrap. Then:
#   cp backend.hcl.example backend.hcl   # fill in the bucket name
#   terraform init -backend-config=backend.hcl -migrate-state
terraform {
  backend "s3" {
    key          = "iot-streaming/compute/terraform.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }
}
