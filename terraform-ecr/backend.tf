# See ../terraform/backend.tf. Init with:
#   terraform init -backend-config=../terraform/backend.hcl -migrate-state
terraform {
  backend "s3" {
    key          = "iot-streaming/ecr/terraform.tfstate"
    region       = "ap-northeast-2"
    encrypt      = true
    use_lockfile = true
  }
}
