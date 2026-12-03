"""Temporal workflows (M7): incident response with human approval, and scheduled retraining.

Temporal orchestrates long-running, stateful processes that must survive restarts: it records
every step, retries failed activities, and can wait hours for a person. It never sits in the
telemetry data path; Kafka and Spark carry the data (ADR-015).
"""
