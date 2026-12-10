# Fixed versus adaptive signal timing

## Methodology

The 9 December 2026 benchmark compared completed fixed and adaptive runs on the same application revision, `94e7f4b`, with identical source files on the integrated release. Each pair shared a local Mosquitto broker and ran sequentially with seed 42, empty starting queues, and 180 one-second simulation ticks. Each approach drew one Bernoulli arrival per tick. The probability order below is North, South, East, West.

| Scenario | North | South | East | West |
| --- | ---: | ---: | ---: | ---: |
| Balanced | 0.30 | 0.30 | 0.30 | 0.30 |
| Heavy North–South | 0.80 | 0.80 | 0.20 | 0.20 |

Both modes used `--wait-for-mqtt` so connection setup did not consume simulation ticks. The evaluator accepted both pairs after checking run compatibility, equal per-road arrivals at every tick, complete telemetry, and consistent green starts after actuator readiness. Each run recorded 180 MQTT-ready ticks. Tick 0 reported sensor staleness during startup, and the next 179 ticks reported normal operation. The results include tick 0.

Waiting time is departure tick minus arrival tick, measured only for vehicles that departed. Mean total queue averages the combined queue after service across all observed ticks. Remaining queue is the final combined queue. Throughput is departures per simulated minute.

## Balanced traffic

| Metric | Fixed | Adaptive |
| --- | ---: | ---: |
| Ticks | 180 | 180 |
| Vehicles arrived | 231 | 231 |
| Vehicles departed | 200 | 205 |
| Vehicles remaining | 31 | 26 |
| Mean wait (s) | 17.07 | 19.21 |
| Maximum wait (s) | 42 | 52 |
| Throughput (vehicles/min) | 66.67 | 68.33 |
| Mean total queue (vehicles) | 22.01 | 23.94 |

Adaptive timing served five more vehicles and left five fewer vehicles queued at the cutoff. Fixed timing kept queues shorter on average and produced lower mean and maximum waits among served vehicles.

## Heavy North–South traffic

| Metric | Fixed | Adaptive |
| --- | ---: | ---: |
| Ticks | 180 | 180 |
| Vehicles arrived | 366 | 366 |
| Vehicles departed | 227 | 219 |
| Vehicles remaining | 139 | 147 |
| Mean wait (s) | 33.45 | 37.29 |
| Maximum wait (s) | 77 | 86 |
| Throughput (vehicles/min) | 75.67 | 73.00 |
| Mean total queue (vehicles) | 69.24 | 76.52 |

Fixed timing served eight more vehicles, left eight fewer queued, and produced lower mean and maximum waits and a lower mean total queue.

## Performance comparison

![Grouped bar charts comparing throughput and mean wait for each scenario and timing mode](../assets/charts/throughput-and-wait.png)

![Grouped bar charts comparing mean total queue and final queue for each scenario and timing mode](../assets/charts/queues.png)

## Conclusions and limitations

The balanced run showed a trade-off between the number of vehicles served and how long served vehicles waited. The heavy North–South run favored fixed timing on every measured outcome that differed. Together these runs show that the observed benefit of adaptive timing depends on the scenario and the metric.

One seed provides one arrival sequence per scenario. It gives no estimate of variability across seeds. The 180-tick window includes startup effects and can end mid-cycle, so the final queue depends in part on where the observation stops. Served-vehicle wait also excludes vehicles still queued at the cutoff. A broader evaluation would use longer windows, multiple seeds, and per-approach results, with variability reported alongside averages.

## Reproduce the comparison

Start Mosquitto as described in the [README](../README.md#run-locally). Run each command in order and record the run ID printed by each process.

```sh
python main.py --db benchmark.sqlite3 --mode fixed --seed 42 --ticks 180 --wait-for-mqtt
python main.py --db benchmark.sqlite3 --mode adaptive --seed 42 --ticks 180 --wait-for-mqtt
python main.py --db benchmark.sqlite3 --mode fixed --seed 42 --ticks 180 --wait-for-mqtt --arrivals 0.80 0.80 0.20 0.20
python main.py --db benchmark.sqlite3 --mode adaptive --seed 42 --ticks 180 --wait-for-mqtt --arrivals 0.80 0.80 0.20 0.20
```

For each scenario, substitute its two run IDs below. The evaluator prints JSON with the metrics in the tables.

```sh
python evaluation.py --db benchmark.sqlite3 --fixed FIXED_RUN_ID --adaptive ADAPTIVE_RUN_ID
```
