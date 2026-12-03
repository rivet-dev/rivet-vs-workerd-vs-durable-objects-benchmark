# workerd cluster vs Cloudflare Durable Objects vs Rivet

The same stateful actor workload from 1,024 to 50,000 concurrent actors on a self-hosted workerd cluster
(v1.20261202.1), Cloudflare Durable Objects and Rivet 3.1.1. workerd and Rivet ran on identical Azure machines.

![Failed or slow writes](results/reliability.png)

![p99 write latency](results/latency.png)

![Storage request cost per month](results/cost.png)

## Workload

Each actor is awake for 60 s, makes one 64-byte SQLite upsert every 10 s (±20%), then sleeps and is replaced by a new
actor, so the number of awake actors stays at the target. Each level ramps up, settles for 2 minutes and holds for
5 minutes; every number comes from the hold. One client (`driver/churn.mjs`) drives every platform over WebSockets and
reconnects with backoff.

## Results

**Failed or slow writes:** writes that failed or took longer than 1 s, as a share of every write the full population
should have made in the hold (writes never acknowledged or never sent count). For Durable Objects only writes it sent
count: the writes it never made while a replacement object connected over the internet depend
on the client's network path, not on Cloudflare's storage.

| Actors | Nodes (self-hosted) | workerd cluster | Durable Objects | Rivet |
| ---: | ---: | ---: | ---: | ---: |
| 1,024 | 6 | 0% | 0.010% | 0% |
| 2,000 | 6 | 0% | 0.002% | 0% |
| 5,000 | 6 | 0.02% | 0.007% | 0% |
| 10,000 | 6 | 3.2% | 0.005% | 0% |
| 15,000 | 12 | 0.3% | 0.002% | 0% |
| 20,000 | 12 | 5.2% | 0.01% | 0% |
| 25,000 | 24 | 2.2% | 0.003% | 0% |
| 50,000 | 24 | 22% | 0.1% | 0% |

**p99 write latency:** client send to acknowledgement, every acknowledged write in the hold.

| Actors | Nodes (self-hosted) | workerd cluster | Durable Objects | Rivet |
| ---: | ---: | ---: | ---: | ---: |
| 1,024 | 6 | 149 ms | 51 ms | 3.6 ms |
| 2,000 | 6 | 124 ms | 51 ms | 3.8 ms |
| 5,000 | 6 | 362 ms | 51 ms | 4.4 ms |
| 10,000 | 6 | 1.4 s | 54 ms | 6.4 ms |
| 15,000 | 12 | 513 ms | 73 ms | 5.3 ms |
| 20,000 | 12 | 1.6 s | 119 ms | 6.2 ms |
| 25,000 | 24 | 1.2 s | 115 ms | 5.2 ms |
| 50,000 | 24 | 3.1 s | 102 ms | 9.2 ms |

**Storage request cost per month:** workerd's and Rivet's object-storage requests priced at S3 rates (GET $0.0004,
PUT/LIST $0.005 per 1,000; DELETE free); Durable Objects' SQLite rows read and written at Cloudflare list price, with no
free allowance. Projected to a 730-hour month. Compute, disks and stored bytes are not included.

| Actors | Nodes (self-hosted) | workerd cluster | Durable Objects | Rivet |
| ---: | ---: | ---: | ---: | ---: |
| 1,024 | 6 | $2,676 | $358 | $216 |
| 2,000 | 6 | $5,153 | $700 | $212 |
| 5,000 | 6 | $12,835 | $1,747 | $233 |
| 10,000 | 6 | $25,370 | $3,493 | $242 |
| 15,000 | 12 | $38,246 | $5,243 | $312 |
| 20,000 | 12 | $50,562 | $6,222 | $356 |
| 25,000 | 24 | $63,740 | $8,737 | $459 |
| 50,000 | 24 | $122,897 | $15,555 | $544 |

Data behind the charts: [`results/summary.json`](results/summary.json), [`results/cost.json`](results/cost.json).

## Setup

- **Hardware:** Azure eastus2, 16 vCPU / 64 GB nodes (`Standard_D16as_v7`, some `D16ads_v7` at 24 nodes), each with a
  1 TiB Premium SSD v2 disk; 6 nodes to 10,000 actors, 12 to 20,000, 24 to 50,000. 8 vCPU load generators, at most
  12,500 connections each.
- **workerd:** one `workerd serve --experimental` process per node in cluster mode, the default documented setup, with
  systemd restarting any process that exits. Cluster mode supports only `s3://` and `gs://` buckets, so each node
  reaches Azure Blob through a loopback gateway (`gateway/s3-to-azure.mjs`) that makes exactly one Blob call per S3 call.
- **Rivet:** the engine and its actor node on every node (`rivet/`).
- **Durable Objects:** the same Durable Object as workerd (`durable-object/app`) on Workers Paid. 1K–25K were driven
  from the Azure load generators over the internet (five-minute holds). 20K and 50K were driven from 94 Cloudflare
  Containers (`cloudflare-loadgen/`), run in parallel with two-minute holds.

## Versions

| | Version | sha256 |
| --- | --- | --- |
| Rivet Engine | 3.1.1 (`rivetdev/engine:3.1.1`, linux/amd64) | `a293e576cd6a300f003979f8b61d8bb9cb1d74d86f9a144bd6c2bd70e8faf5a1` |
| RivetKit | 3.1.1 | `pnpm-lock.yaml` |
| workerd | v1.20261202.1 (commit `2358d16`), `workerd-linux-64` release | `e1d34dbabe212b89b763bb5995afc661e64eb1d439d1f5977bf2889765e280ce` |
| Node.js | 24.10.0 | `2642f4428869aca32443660fd71b3918e2be1277a899bdcaeb64c93b54b5af17` |

`scripts/fetch.py` downloads each artifact and refuses any whose hash differs.

## Reproduce

Requires Linux x86-64, Python 3.11+, Node 24, pnpm 10.13.1, Chromium, Azure CLI (logged in), Terraform 1.5+, SSH, rsync,
curl and jq. For Cloudflare, a Workers Paid account (`CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`). The Rivet and
workerd sweep takes about three hours of machine time on up to 32 VMs.

```bash
mkdir -p .local
python3 scripts/fetch.py                       # pinned binaries + pnpm install
cp infra/azure/terraform.tfvars.example infra/azure/terraform.tfvars   # set resource group and your SSH source CIDR
terraform -chdir=infra/azure init
terraform -chdir=infra/azure apply
terraform -chdir=infra/azure output -json inventory > .local/infra.json
python3 scripts/storage.py                     # one Blob account per platform
python3 scripts/prepare-disks.py && python3 scripts/setup.py && python3 scripts/bootstrap.py
python3 scripts/run.py --platform both --smoke # optional: 8 actors on each platform
scripts/sweep.sh "$(date -u +%Y%m%dT%H%MZ)"                    # Rivet and workerd
scripts/sweep.sh --with-cloudflare "$(date -u +%Y%m%dT%H%MZ)"  # also Cloudflare Durable Objects (1K–25K)
terraform -chdir=infra/azure destroy           # when finished
```

`scripts/sweep.sh` resizes the cluster for each group of levels, reinstalls the services, runs Rivet then workerd (and
Cloudflare with `--with-cloudflare`), collects request counts, and deallocates the VMs. It writes
`results/<run>-summary.json` (`scripts/analyze.py`), `results/<run>-cost.json` (`scripts/cost.py`) and the charts in
`results/<run>-chart/` (`report/charts.py`). Each run directory keeps the exact driver, app, config and version pins it
used in `source/`.

Durable Objects at 20K and 50K: in `cloudflare-loadgen/`, `wrangler deploy`, set the secrets `LG_TOKEN`, `BENCH_TOKEN`
and `TARGET_URL` (the Durable Object Worker from `scripts/cloudflare-deploy.py`), then `POST /start` with the shards
(750 connections per container) and read each container's summary from `GET /status`.

To redraw the charts from `results/`: `python3 report/charts.py`. Tests: `pnpm test`.
