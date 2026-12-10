"""AgenticOps (M11): a crew of specialist agents that investigate incidents and security findings.

Four agents, each with a narrow job and only the read-only tools that job needs:

* **telemetry analyst**: what do health and metrics say about the devices involved?
* **root-cause investigator**: which device or link most likely started it, and why?
* **config/security checker**: did a configuration change or a security finding play a part?
* **fix proposer**: pick one action from a fixed catalogue, given the three reports.

They are orchestrated by a Temporal workflow (``infraguard.workflows.agentic``) and never change
anything themselves. A proposal is checked by code (``guardrails``), recorded in a hash-chained
audit log (``audit``), and only acted on after a named person approves it (ADR-021, ADR-022).
"""
