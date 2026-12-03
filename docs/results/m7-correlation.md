# M7 results: incident correlation on scripted fault scenarios

Produced by `benchmarks/correlation_scenarios.py` on 2026-12-02. Machine: x86_64, 4 vCPUs, Python 3.12.3. Fabric: 52 devices, 96 links (4 spines, 16 leaves, 32 single-homed hosts). Each cell sums 5 seeds x 24 h. Faults are a random mix of device down, link down and degraded optics, plus 10 unrelated noise alerts per hour. Window 120 s, resolve after 10 quiet minutes; fixed before the first run.

Modes: **none** = one incident per alert; **time** = group anything within the window; **hops** = group devices within 1 hop (BFS radius); **links** = group alerts that touch the same link in the inventory (the default).

| Faults/h | Mode | Alerts | Incidents | Reduction (all / real) | Missed faults | Split faults | Mixed incidents | Root cause correct | Noise kept apart | Time |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2 | none | 2,157 | 2,157 | 1.00 / 1.00 | 0 of 240 (0.0%) | 197 | 0 | 355 of 957 | 1200 of 1200 | 0.01 s |
| 2 | time | 2,157 | 951 | 2.27 / 4.31 | 18 of 240 (7.5%) | 0 | 18 | 208 of 222 | 522 of 1200 | 0.33 s |
| 2 | hops | 2,157 | 1,134 | 1.90 / 4.31 | 18 of 240 (7.5%) | 0 | 18 | 208 of 222 | 833 of 1200 | 0.33 s |
| 2 | links | 2,157 | 1,429 | 1.51 / 4.00 | 1 of 240 (0.4%) | 0 | 1 | 239 of 239 | 1181 of 1200 | 0.23 s |
| 10 | none | 6,058 | 6,058 | 1.00 / 1.00 | 0 of 1200 (0.0%) | 983 | 0 | 1798 of 4858 | 1200 of 1200 | 0.05 s |
| 10 | time | 6,058 | 1,124 | 5.39 / 6.40 | 441 of 1200 (36.8%) | 0 | 292 | 666 of 759 | 277 of 1200 | 1.59 s |
| 10 | hops | 6,058 | 1,231 | 4.92 / 6.40 | 441 of 1200 (36.8%) | 0 | 292 | 665 of 759 | 443 of 1200 | 1.65 s |
| 10 | links | 6,058 | 2,327 | 2.60 / 4.21 | 47 of 1200 (3.9%) | 0 | 41 | 1153 of 1153 | 1166 of 1200 | 0.97 s |
| 30 | none | 16,171 | 16,171 | 1.00 / 1.00 | 0 of 3600 (0.0%) | 3036 | 0 | 5433 of 14971 | 1200 of 1200 | 0.12 s |
| 30 | time | 16,171 | 1,011 | 16.00 / 16.24 | 2678 of 3600 (74.4%) | 0 | 670 | 653 of 922 | 73 of 1200 | 6.11 s |
| 30 | hops | 16,171 | 1,041 | 15.53 / 16.24 | 2678 of 3600 (74.4%) | 0 | 670 | 653 of 922 | 114 of 1200 | 6.32 s |
| 30 | links | 16,171 | 4,244 | 3.81 / 4.83 | 500 of 3600 (13.9%) | 0 | 262 | 3089 of 3100 | 1138 of 1200 | 3.33 s |

Replay check: the 10 faults/h, seed 1 alerts, shuffled and with 50 duplicates added, gave 463 incidents; 463 of 463 incident IDs are identical to the first run.
