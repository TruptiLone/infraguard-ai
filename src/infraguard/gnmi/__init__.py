"""gNMI telemetry collection (M8): a read-only Subscribe client for network devices.

* ``paths``: gNMI paths as text (``/interfaces/interface[name=Ethernet1]/state``) and back.
* ``mapping``: which device paths become which InfraGuard metrics, per platform profile.
* ``collector``: one long-lived Subscribe stream per device, with reconnect, backoff with
  jitter, stale-stream detection and lockout-safe handling of rejected credentials.
* ``labdevice``: a gNMI server that behaves like a small switch, for tests and the local lab
  when Containerlab is not available.

The collector only ever calls Capabilities, Get and Subscribe. It has no code path to Set
(ADR-016).
"""
