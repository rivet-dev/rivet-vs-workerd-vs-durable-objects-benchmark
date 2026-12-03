#!/usr/bin/env bash
# The full sweep: at each node count, Rivet then workerd on the same machines, one sustained
# five-minute hold per level, each platform on a fresh bucket prefix. Then Azure's request counters
# are exported and every hold is analyzed (reliability, write latency) and priced (storage cost).
# With --with-cloudflare it also deploys the same Durable Object app to Cloudflare (Workers Paid) and
# runs every level against it from the 8 load generators, with no platform nodes.
# Runs after the one-time setup in README.md (fetch.py, terraform init, storage.py).
# Usage: scripts/sweep.sh RUN_ID [--with-cloudflare]
#   --with-cloudflare needs CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID
#   (Workers Scripts edit, Account Analytics read).
set -euo pipefail
cd "$(dirname "$0")"
PY=python3
TF=(terraform -chdir=../infra/azure)
RUN_ID=${1:?usage: scripts/sweep.sh RUN_ID [--with-cloudflare]}
CLOUDFLARE=0
[ "${2:-}" = --with-cloudflare ] && CLOUDFLARE=1

# Deploy first so setup.py gives every load generator the deployment's shared token.
if [ "$CLOUDFLARE" = 1 ]; then $PY cloudflare-deploy.py; fi

GROUPS_RUN=()
group() { # label node_count loadgen_count workload
	local label=$1 nodes=$2 loadgens=$3 workload=$4 name="$RUN_ID-$1"
	"${TF[@]}" apply -auto-approve -var "node_count=$nodes" -var "loadgen_count=$loadgens"
	"${TF[@]}" output -json inventory >../.local/infra.json
	# New VMs need a minute or two before SSH answers.
	for i in $(seq 1 30); do $PY prepare-disks.py && break; [ "$i" = 30 ] && exit 1; sleep 10; done
	$PY setup.py
	for platform in rivet workerd; do
		$PY stop.py
		$PY fresh-prefix.py
		if [ "$platform" = rivet ]; then $PY bootstrap.py; fi
		# --observe: never stop early; ramp, settle and hold the full five minutes and record every failure.
		$PY run.py --platform "$platform" --workload "$workload" --name "$name" --observe
	done
	GROUPS_RUN+=("$name")
}

group six 6 2 workload-sustained-6nodes.json              # 1,024 / 2,000 / 5,000 / 10,000
group twelve 12 2 workload-sustained-12nodes.json         # 15,000 / 20,000
group twentyfour 24 2 workload-sustained-24nodes.json     # 25,000
group fifty 24 8 workload-sustained-24nodes-50k.json      # 50,000 (8 load generators)

if [ "$CLOUDFLARE" = 1 ]; then
	# Same 8 load generators, no platform nodes: the clients reach Cloudflare over the internet.
	$PY stop.py
	jq '.nodes = []' ../.local/infra.json >../.local/infra-cloudflare.json
	BENCH_INVENTORY=../.local/infra-cloudflare.json $PY run.py --platform cloudflare \
		--workload workload-sustained-cloudflare.json --name "$RUN_ID-cloudflare" --observe
	$PY collect-cloudflare.py "$RUN_ID-cloudflare" --wait   # waits for every measured minute to reach the analytics API
fi

# Azure Monitor delivers request counters a few minutes late; --wait allows for that.
for name in "${GROUPS_RUN[@]}"; do $PY collect.py "$name" --platform both --wait; done
$PY stop.py --deallocate
$PY analyze.py "$RUN_ID"   # reliability + write latency -> results/RUN_ID-summary.json
$PY cost.py "$RUN_ID"      # storage cost              -> results/RUN_ID-cost.json
$PY ../report/charts.py --summary "../results/$RUN_ID-summary.json" --cost "../results/$RUN_ID-cost.json" "../results/$RUN_ID-chart"
