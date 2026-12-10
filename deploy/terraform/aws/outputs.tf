output "cluster_name" {
  description = "aws eks update-kubeconfig --name <this> --region <region>"
  value       = aws_eks_cluster.main.name
}

output "cluster_endpoint" {
  value = aws_eks_cluster.main.endpoint
}

output "kafka_bootstrap_brokers" {
  description = "INFRAGUARD_KAFKA_BOOTSTRAP_SERVERS (SASL/SCRAM over TLS, port 9096)"
  value       = aws_msk_cluster.main.bootstrap_brokers_sasl_scram
}

output "kafka_secret_arns" {
  description = "Secrets Manager entries holding each Kafka user's password"
  value       = { for u, s in aws_secretsmanager_secret.kafka : u => s.arn }
}
