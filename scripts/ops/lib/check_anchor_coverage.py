"""Require a tail in the copied anchor for every nonempty chain in the dump snapshot."""

import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    try:
        chains = json.load(source)["chains"]
        if not isinstance(chains, dict):
            raise ValueError("chains must be an object")
    except (ValueError, TypeError, KeyError) as exc:
        sys.exit(f"ERROR: Invalid audit anchor: {exc}. Run verify_audit_chain and retry the backup.")

for line in sys.stdin:
    chain = line.rstrip("\n")
    entry = chains.get(chain)
    if not isinstance(entry, dict) or not isinstance(entry.get("last_entry_hash"), str) or not entry["last_entry_hash"]:
        sys.exit(f"ERROR: Missing audit anchor for {chain}. Run verify_audit_chain and retry the backup.")
