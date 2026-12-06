variable "aws_region" {
  description = "리소스를 생성할 AWS 리전"
  type        = string
  default     = "ap-northeast-2"
}

variable "project_name" {
  description = "리소스 이름 앞에 붙일 프로젝트 접두사"
  type        = string
  default     = "iot-streaming"
}

variable "vpc_cidr" {
  description = "VPC의 IP 주소 대역"
  type        = string
  default     = "10.1.0.0/16"
}

variable "cluster_version" {
  description = "EKS Kubernetes 버전"
  type        = string
  default     = "1.34"
}

variable "cluster_endpoint_public_access_cidrs" {
  description = "EKS API 엔드포인트에 접근을 허용할 CIDR 목록. 본인 공인 IP/32로 좁힐 것"
  type        = list(string)
  default     = ["0.0.0.0/0"]

  validation {
    condition     = length(var.cluster_endpoint_public_access_cidrs) > 0
    error_message = "최소 한 개의 CIDR이 필요합니다."
  }
}

variable "node_instance_type" {
  description = "EKS 워커 노드로 사용할 EC2 인스턴스 타입"
  type        = string
  default     = "t3.small"
}

variable "node_capacity_type" {
  description = "ON_DEMAND 또는 SPOT. 데모/부하 테스트 세션은 SPOT으로 비용 절감 가능"
  type        = string
  default     = "ON_DEMAND"

  validation {
    condition     = contains(["ON_DEMAND", "SPOT"], var.node_capacity_type)
    error_message = "ON_DEMAND 또는 SPOT만 가능합니다."
  }
}

variable "node_min_size" {
  type    = number
  default = 1
}

variable "node_desired_size" {
  type    = number
  default = 2
}

variable "node_max_size" {
  type    = number
  default = 3
}

variable "kinesis_shard_count" {
  description = "Kinesis 샤드 수 (샤드당 쓰기 1MB/s 또는 1,000 records/s)"
  type        = number
  default     = 1
}

variable "reading_ttl_days" {
  description = "센서 데이터 보관 일수. stream-processor가 expires_at에 같은 값을 씀"
  type        = number
  default     = 30
}

variable "enable_kinesis_interface_endpoint" {
  description = "Kinesis Interface VPC Endpoint 생성 여부. AZ당 시간 요금이 있어 기본 꺼둠"
  type        = bool
  default     = false
}

variable "alarm_email" {
  description = "CloudWatch 알람을 받을 이메일. 비워두면 SNS 구독을 만들지 않음"
  type        = string
  default     = ""
}
