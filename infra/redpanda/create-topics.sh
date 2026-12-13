#!/usr/bin/env bash
# Creates the Kafka topics the demo shop uses and sets the cluster options they
# rely on. Idempotent: runs on every `make up-core`. rpk reads the broker and admin addresses from RPK_BROKERS and
# RPK_ADMIN_HOSTS (set in docker-compose.yml).
set -euo pipefail

# Dev mode turns topic auto-creation on. Turn it off: a producer with a typo in
# a topic name should fail loudly instead of silently creating a new topic.
rpk cluster config set auto_create_topics_enabled false

# Publish consumer group lag (redpanda_kafka_consumer_group_lag_sum/_max) on
# /public_metrics, for the consumer lag alert and dashboard. Lag is computed by
# a background loop, every 60 s by default; 15 s matches the Prometheus scrape.
rpk cluster config set enable_consumer_group_metrics '["group","partition","consumer_lag"]'
rpk cluster config set consumer_group_lag_collection_interval_sec 15

# 3 partitions: up to 3 consumers in one group can share the load. Replication
# factor 1 because this is a single-node dev broker.
TOPICS=(orders.created payments.succeeded payments.failed payments.dlq)

for topic in "${TOPICS[@]}"; do
  if rpk topic describe "$topic" >/dev/null 2>&1; then
    echo "topic exists: $topic"
  else
    rpk topic create "$topic" --partitions 3 --replicas 1
  fi
done
