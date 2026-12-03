#!/usr/bin/env python3
"""Create isolated Azure Blob accounts for the two self-hosted platforms."""
import datetime
import json
import os
from pathlib import Path
import secrets
import subprocess

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"


def az(*args, env=None):
    return subprocess.check_output(["az", *args, "-o", "json"], env=env, text=True)


def main():
    infra = json.loads((LOCAL / "infra.json").read_text())
    path = LOCAL / "storage.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    secret_path = LOCAL / "storage-keys.json"
    keys = json.loads(secret_path.read_text()) if secret_path.exists() else {}
    for platform in ("rivet", "workerd"):
        if platform not in data:
            name = f"b{platform}{secrets.token_hex(4)}"
            account = json.loads(az("storage", "account", "create", "--name", name,
                "--resource-group", infra["resource_group"], "--location", infra["location"],
                "--sku", "Standard_LRS", "--kind", "StorageV2", "--min-tls-version", "TLS1_2",
                "--allow-blob-public-access", "false", "--tags", "purpose=slow-writes-benchmark"))
            data[platform] = {"account": name, "resource_id": account["id"], "container": "benchmark"}
            path.write_text(json.dumps(data, indent=2) + "\n")
        name = data[platform]["account"]
        if platform not in keys:
            response = json.loads(az("storage", "account", "keys", "list", "--account-name", name,
                                      "--resource-group", infra["resource_group"]))
            keys[platform] = response[0]["value"]
            fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(keys, f)
        env = dict(os.environ, AZURE_STORAGE_KEY=keys[platform])
        az("storage", "container", "create", "--account-name", name,
           "--name", data[platform]["container"], env=env)
        if platform == "workerd" and "workerd_sas" not in keys:
            # The S3 gateway authenticates with a container-scoped SAS, never the account key.
            expiry = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=30)).strftime("%Y-%m-%dT%H:%MZ")
            keys["workerd_sas"] = json.loads(az("storage", "container", "generate-sas", "--account-name", name,
                "--name", data[platform]["container"], "--permissions", "racwdl", "--expiry", expiry, "--https-only", env=env))
            fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(keys, f)
        print(f"{platform}: dedicated Azure Blob account ready", flush=True)


if __name__ == "__main__":
    main()
