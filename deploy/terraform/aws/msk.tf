# Managed Kafka with the same security model as the local broker (ADR-019): TLS only, SASL
# SCRAM-SHA-512, one user per service, no unauthenticated access. Brokers sit in the private
# subnets and accept connections only from the EKS nodes.

resource "aws_security_group" "msk" {
  name        = "${local.name}-msk"
  description = "MSK brokers: SASL/SCRAM over TLS from EKS nodes only"
  vpc_id      = aws_vpc.main.id
}

resource "aws_vpc_security_group_ingress_rule" "msk_from_nodes" {
  security_group_id            = aws_security_group.msk.id
  referenced_security_group_id = aws_eks_cluster.main.vpc_config[0].cluster_security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 9096
  to_port                      = 9096
  description                  = "SASL/SCRAM + TLS"
}

resource "aws_vpc_security_group_egress_rule" "msk_all" {
  security_group_id = aws_security_group.msk.id
  ip_protocol       = "-1"
  cidr_ipv4         = var.vpc_cidr
}

resource "aws_msk_configuration" "main" {
  name           = local.name
  kafka_versions = [var.kafka_version]

  # Same choices as the local broker: no auto-created topics, deny when no ACL matches.
  server_properties = <<-PROPS
    auto.create.topics.enable=false
    allow.everyone.if.no.acl.found=false
    min.insync.replicas=1
  PROPS
}

resource "aws_msk_cluster" "main" {
  cluster_name           = local.name
  kafka_version          = var.kafka_version
  number_of_broker_nodes = length(local.azs)

  broker_node_group_info {
    instance_type   = var.msk_instance_type
    client_subnets  = aws_subnet.private[*].id
    security_groups = [aws_security_group.msk.id]
    storage_info {
      ebs_storage_info {
        volume_size = 20
      }
    }
  }

  client_authentication {
    unauthenticated = false
    sasl {
      scram = true
    }
  }

  encryption_info {
    encryption_at_rest_kms_key_arn = aws_kms_key.main.arn
    encryption_in_transit {
      client_broker = "TLS"
      in_cluster    = true
    }
  }

  configuration_info {
    arn      = aws_msk_configuration.main.arn
    revision = aws_msk_configuration.main.latest_revision
  }
}

# MSK reads SCRAM credentials from Secrets Manager secrets named AmazonMSK_*, encrypted with a
# customer-managed key. Passwords are generated here and never written to the repository.
resource "random_password" "kafka" {
  for_each = var.kafka_users
  length   = 32
  special  = false
}

resource "aws_secretsmanager_secret" "kafka" {
  for_each   = var.kafka_users
  name       = "AmazonMSK_${local.name}_${each.key}"
  kms_key_id = aws_kms_key.main.arn
}

resource "aws_secretsmanager_secret_version" "kafka" {
  for_each  = var.kafka_users
  secret_id = aws_secretsmanager_secret.kafka[each.key].id
  secret_string = jsonencode({
    username = each.key
    password = random_password.kafka[each.key].result
  })
}

resource "aws_msk_scram_secret_association" "main" {
  cluster_arn     = aws_msk_cluster.main.arn
  secret_arn_list = [for s in aws_secretsmanager_secret.kafka : s.arn]
  depends_on      = [aws_secretsmanager_secret_version.kafka]
}

data "aws_iam_policy_document" "kafka_secrets" {
  statement {
    sid       = "AllowMSKToReadScramSecrets"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["kafka.amazonaws.com"]
    }
  }
}

resource "aws_secretsmanager_secret_policy" "kafka" {
  for_each   = var.kafka_users
  secret_arn = aws_secretsmanager_secret.kafka[each.key].arn
  policy     = data.aws_iam_policy_document.kafka_secrets.json
}
