# M5 results: Spark batch scoring on the Cisco port-flap data

Produced by `benchmarks/score_cisco_spark.py` on 2026-12-02. Machine: x86_64, 4 vCPUs; Spark `local[4]`; model `infraguard-iforest` version 1. Input: the interface metrics of the hour as Parquet; output collected to the driver instead of written to the database.

| Measure | Value |
|---|---:|
| Raw interface events in | 1,884,873 |
| Interfaces | 638 |
| Score rows out (interface x 10 s) | 230,353 |
| Wall time, read to collected scores | 25.9 s |
| Throughput | 72,859 raw events/s |
| Rows flagged | 113 |
| Detector used | iforest |
| Rows present in both offline frame and Spark output | 230,353 of 230,353 |
| Rows with the same verdict offline and in Spark | 230,353 of 230,353 |
