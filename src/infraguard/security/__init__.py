"""Configuration security (M8): snapshots, approved baselines, diffs and policy findings.

Every few minutes the security service reads each device's configuration over gNMI ``Get``
(read-only), reduces it to a canonical form and hashes it. A hash that differs from the
approved baseline is an *unapproved change*; policy rules flag insecure settings; collector
status flags devices whose telemetry went stale or that reject our credentials (ADR-017).
"""
