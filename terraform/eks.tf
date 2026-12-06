module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 20.0"

  cluster_name    = "${var.project_name}-cluster"
  cluster_version = var.cluster_version

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  # Public endpoint stays (no VPN/bastion in this project), but only from the
  # CIDRs listed in var.cluster_endpoint_public_access_cidrs instead of 0.0.0.0/0.
  cluster_endpoint_public_access       = true
  cluster_endpoint_public_access_cidrs = var.cluster_endpoint_public_access_cidrs

  enable_cluster_creator_admin_permissions = true
  enable_irsa                              = true

  # Control plane audit/authenticator logs to CloudWatch: who did what to the cluster.
  cluster_enabled_log_types              = ["audit", "authenticator"]
  cloudwatch_log_group_retention_in_days = 7

  # Add-ons managed by Terraform instead of patched by hand with kubectl.
  # Previously prefix delegation was turned on with `kubectl set env daemonset aws-node`,
  # which silently disappeared every time the cluster was destroyed and recreated.
  cluster_addons = {
    vpc-cni = {
      most_recent    = true
      before_compute = true # CNI config must exist before nodes join, so max-pods is computed with prefix delegation
      configuration_values = jsonencode({
        env = {
          ENABLE_PREFIX_DELEGATION = "true"
          WARM_PREFIX_TARGET       = "1"
        }
        # Turns on the network policy agent so the NetworkPolicies in the manifests repo are enforced.
        enableNetworkPolicy = "true"
      })
    }
    coredns = {
      most_recent = true
    }
    kube-proxy = {
      most_recent = true
    }
    # Required by the HorizontalPodAutoscalers in the manifests repo.
    metrics-server = {
      most_recent = true
    }
  }

  # The EKS metrics-server add-on listens on 10251, which the module's default node
  # security group rules don't open to the control plane. Without this the Metrics API
  # times out and the HPAs show cpu: <unknown> (found in the validation session).
  node_security_group_additional_rules = {
    ingress_cluster_metrics_server = {
      description                   = "Control plane to metrics-server"
      protocol                      = "tcp"
      from_port                     = 10251
      to_port                       = 10251
      type                          = "ingress"
      source_cluster_security_group = true
    }
  }

  eks_managed_node_groups = {
    default = {
      # AL2023 is the only EKS-optimized Amazon Linux AMI for Kubernetes 1.33+.
      # Its bootstrap (nodeadm) doesn't run /etc/eks/bootstrap.sh, so the old
      # pre_bootstrap_user_data that rewrote bootstrap.sh had no effect. With
      # prefix delegation set on the vpc-cni add-on before the node group exists,
      # the managed node group computes max-pods (110 on t3.small) by itself.
      ami_type       = "AL2023_x86_64_STANDARD"
      instance_types = [var.node_instance_type]
      capacity_type  = var.node_capacity_type

      min_size     = var.node_min_size
      max_size     = var.node_max_size
      desired_size = var.node_desired_size

      update_config = {
        max_unavailable = 1
      }

      labels = {
        workload = "general"
      }
    }
  }

  tags = {
    Project = var.project_name
  }
}
