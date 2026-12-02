# M2 learning note: working with real network telemetry

## What M2 adds
- A **manifest** (`data/manifests/cisco-ie-portflap.json`) that pins the dataset's upstream
  commit, URL, licence, size and SHA-256. `make data` downloads and verifies it; raw data never
  enters git.
- **Ground-truth labels** (`data/labels/cisco_portflap_events.csv`) transcribed from the
  dataset's case file and converted from PDT to UTC. Labels live apart from features.
- A **replay adapter** (`infraguard.collectors.cisco_ie`) that turns the dataset's wide CSV into
  the same `TelemetryEvent` v1 the simulator produces, so everything downstream is unchanged.
- A **reproducible analysis** (`make eda`) that writes
  [`docs/results/m2-cisco-portflap-eda.md`](../results/m2-cisco-portflap-eda.md).

## Concepts to be able to explain
- **Model-driven telemetry and YANG paths.** A router streams named data trees (encoding paths)
  such as `infra-statistics/interfaces/interface/latest/generic-counters`. Each path has leaves
  (`bytes-received`, `crc-errors`). gNMI and IOS-XR MDT deliver these on a fixed cadence
  (about 5 s here) or on change.
- **Wide vs long data.** The CSV has one column per leaf of every path, mostly empty. We convert
  it to a long format (one event per value) because that is what a stream processor and a
  time-series database handle well. Empty means "not part of this path", not zero.
- **Counters vs smoothed rates.** The device's own `data-rate` leaf is an exponentially smoothed
  average; after a port went down it took 71 s to fall below 10%, while a rate computed from two
  consecutive byte counters dropped within 10 s. For fast detection, derive rates from counters.
- **Do not trust a field because of its name.** `carrier-transitions` never changed on any of
  638 interfaces, even when ports went down. Always verify a signal against labelled events
  before building on it.
- **Detection vs prediction.** These events are operator actions (pulled optics, shutdowns).
  Telemetry shows them as they happen, so we can measure detection delay but not lead time.
- **Label precision.** The case file gives minutes in local time. Observed changes appear up to
  46 s before the labelled minute, which is rounding plus clock differences, not the model
  "seeing the future". Evaluation in M5 must use tolerance windows.
- **Data licences.** CDLA-Permissive-1.0 allows use, modification and sharing with the licence
  text and attribution. We commit only a 32-row fixture with attribution, and fetch the rest.

All findings are also logged in [docs/OBSERVATIONS.md](../OBSERVATIONS.md).

## Try it
```bash
make data            # download + verify the 24.5 MB file
make eda             # regenerate the analysis report (about 75 s)
make up              # start the stack
make replay-cisco    # push 8 million real events through Kafka into TimescaleDB
curl 'localhost:8000/api/v1/devices/spine2/metrics?metric=interface_oper_up&start=2017-09-01T17:10:00Z&end=2017-09-01T17:20:00Z'
```

## Interview questions
1. Why store a dataset manifest with checksums instead of committing the data?
2. A field is empty in a CSV row. When is it correct to treat it as zero, and when not?
3. Why did the device-reported rate react 7 times slower than the counter-derived rate?
4. How would you detect a link going down if the carrier-transitions counter is unreliable?
5. Why can't this dataset be used to claim "we predict port failures 5 minutes ahead"?
6. Your detection fires 46 s *before* the labelled start time. Bug or label issue? How do you tell?
