#!/usr/bin/env python3
"""
Dump committed offsets from a GroupMetadata object in a MAT heap dump.

Usage:
    python3 dump_offsets.py <heap-file> <group-metadata-address> [--output <json>]

The address is the GroupMetadata object address (e.g. 0x727819230).
"""

import subprocess
import json
import sys
import os

MAT_CLI = os.environ.get("MAT_CLI", "mat-cli")


def parse_field(lines, field_name):
    for line in lines:
        if line.startswith(f"- .{field_name}"):
            v = line.split("= ", 1)[1].rsplit(" :", 1)[0].strip()
            if v.startswith('"') and v.endswith('"'):
                v = v[1:-1]
            return v
    return None


def is_error(lines):
    return any(line.startswith("### Error") for line in lines)


def _get_addr(lines, field_name):
    """Extract hex object address from markdown lines like '.field -> Type @0x...'."""
    for l in lines:
        if l.startswith(f"- .{field_name}") or l.startswith(f".{field_name}"):
            # format: .field -> java.util.HashMap @0x7278194b8 [...]
            part = l.split("->")[-1].strip()
            for token in part.split():
                if token.startswith("@0x") or token.startswith("0x"):
                    return token.lstrip("@")
    return None


def mat(o, *args):
    """Inspect an object with given field-paths and return parsed lines."""
    cmd = [MAT_CLI, "inspect-object", heap, "--object", o, "--format", "markdown"]
    for a in args:
        cmd.extend(["--field-paths", a])
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return r.stdout.strip().split("\n")


def extract_offsets(heap, group_addr):
    # Inspect offsets HashMap address from GroupMetadata
    offsets_addr = _get_addr(mat(group_addr, "offsets"), "offsets")
    if not offsets_addr:
        print("Error: could not find offsets field", file=sys.stderr)
        return None

    pending_addr = _get_addr(mat(group_addr, "pendingOffsetCommits"), "pendingOffsetCommits")
    pending_tx_addr = _get_addr(mat(group_addr, "pendingTransactionalOffsetCommits"),
                                "pendingTransactionalOffsetCommits")

    # Dump the offsets HashMap (depth 5 expands table array elements)
    dump = subprocess.run(
        [MAT_CLI, "inspect-object", heap, "--object", offsets_addr, "--dump", "--depth", "5", "--format", "json"],
        capture_output=True, text=True, timeout=120,
    )
    data = json.loads(dump.stdout)

    # Gather key→value pairs from the table array (plus next-chain entries)
    entries = {}

    def scan(obj):
        if isinstance(obj, dict):
            ch = obj.get("_children", [])
            names = [c.get("name") for c in ch]
            if "key" in names and "value" in names and obj.get("kind") == "element":
                ka, va = None, None
                for c in ch:
                    if c.get("name") == "key":
                        ka = c.get("object_address")
                    elif c.get("name") == "value":
                        va = c.get("object_address")
                if ka and va:
                    entries[ka] = va
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    scan(v)
        elif isinstance(obj, list):
            for i in obj:
                scan(i)

    scan(data)

    # Get table address and dump it as text to find next-chain entries
    table_addr = _get_addr(mat(offsets_addr, "table"), "table")
    if table_addr:
        table_dump = subprocess.run(
            [MAT_CLI, "inspect-object", heap, "--object", table_addr, "--dump", "--format", "text"],
            capture_output=True, text=True, timeout=120,
        )
        next_addrs = []
        for line in table_dump.stdout.split("\n"):
            line = line.strip()
            if line.startswith(".next ->"):
                addr = line.split("@")[1].strip().split()[0]
                # Check if this is a valid hex address
                if addr.startswith("0x"):
                    next_addrs.append(addr)

        for na in next_addrs:
            r = subprocess.run(
                [MAT_CLI, "inspect-object", heap, "--object", na,
                 "--field-paths", "key", "--field-paths", "value",
                 "--depth", "1", "--format", "json"],
                capture_output=True, text=True, timeout=60,
            )
            try:
                nd = json.loads(r.stdout)
                ka, va = None, None
                for item in nd.get("items", []):
                    if item.get("name") == "key":
                        ka = item.get("object_address")
                    elif item.get("name") == "value":
                        va = item.get("object_address")
                if ka and va:
                    entries[ka] = va
            except Exception:
                pass

    return {
        "offsets": _resolve_entries(entries),
        "offsetsAddress": offsets_addr,
        "pendingOffsetCommitsAddress": pending_addr,
        "pendingTransactionalOffsetCommitsAddress": pending_tx_addr,
    }


def _resolve_entries(entries):
    """Resolve each key and value into structured offset data."""
    results = []
    for ka, va in entries.items():
        lines = mat(ka, "topic", "partition")
        topic = parse_field(lines, "topic")
        partition = parse_field(lines, "partition")

        lines = mat(va,
                     "offsetAndMetadata.offsetMetadata.offset",
                     "offsetAndMetadata.offsetMetadata.metadata",
                     "offsetAndMetadata.commitTimestamp",
                     "offsetAndMetadata.expireTimestamp")
        offset = parse_field(lines, "offsetAndMetadata.offsetMetadata.offset")
        metadata = parse_field(lines, "offsetAndMetadata.offsetMetadata.metadata")
        commit_ts = parse_field(lines, "offsetAndMetadata.commitTimestamp")
        expire_ts = parse_field(lines, "offsetAndMetadata.expireTimestamp")

        lines = mat(va, "appendedPosition.value.entryId")
        if is_error(lines):
            offset_in_offsets_topic = None
        else:
            offset_in_offsets_topic = parse_field(lines, "appendedPosition.value.entryId")

        results.append({
            "topic": topic or "",
            "partition": partition,
            "offset": offset,
            "metadata": metadata or "",
            "commitTimestamp": commit_ts,
            "expireTimestamp": expire_ts,
            "offsetInOffsetsTopic": offset_in_offsets_topic,
        })

    results.sort(key=lambda x: (x["topic"], int(x.get("partition", 0) or 0)))
    return results


def dump_pending(heap, pending_addr):
    """Dump pendingOffsetCommits HashMap if present."""
    if not pending_addr:
        return None
    r = subprocess.run(
        [MAT_CLI, "inspect-object", heap, "--object", pending_addr, "--dump", "--format", "json"],
        capture_output=True, text=True, timeout=120,
    )
    return _count_entries(r.stdout)


def _count_entries(dump_json):
    """Count entries in a HashMap from its dump JSON."""
    try:
        data = json.loads(dump_json)
        count = [0]

        def count_nodes(obj):
            if isinstance(obj, dict):
                ch = obj.get("_children", [])
                names = [c.get("name") for c in ch]
                if "key" in names and "value" in names and obj.get("kind") == "element":
                    count[0] += 1
                for v in obj.values():
                    if isinstance(v, (dict, list)):
                        count_nodes(v)
            elif isinstance(obj, list):
                for i in obj:
                    count_nodes(i)

        count_nodes(data)
        return count[0]
    except Exception:
        return None


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python3 dump_offsets.py <heap-file> <group-metadata-address> [--output <json>]")
        sys.exit(1)

    heap = sys.argv[1]
    addr = sys.argv[2]
    out_path = None
    if "--output" in sys.argv:
        idx = sys.argv.index("--output")
        out_path = sys.argv[idx + 1]

    result = extract_offsets(heap, addr)
    if result is None:
        sys.exit(1)

    output = {
        "groupId": None,  # filled below
        "offsetCount": len(result["offsets"]),
        "offsets": result["offsets"],
    }

    # Fetch groupId
    lines = mat(addr, "groupId")
    gid = parse_field(lines, "groupId")
    if gid:
        output["groupId"] = gid
    else:
        output["groupId"] = addr

    print(f"Group: {output['groupId']}  ({output['offsetCount']} offsets)")
    print(f"{'Topic':<85} {'Part':<6} {'Offset':<14} {'CommmitTS':<22} {'ExpireTS':<22} {'offsetsTopicEntry':<16}")
    print("=" * 165)
    for d in output["offsets"]:
        t = d["topic"]
        if t.startswith("persistent://"):
            t = t[len("persistent://"):]
        print(f"{t:<85} {str(d['partition']):<6} {str(d['offset']):<14} {str(d['commitTimestamp']):<22} {str(d['expireTimestamp']):<22} {str(d['offsetInOffsetsTopic']):<16}")

    if out_path:
        with open(out_path, "w") as f:
            json.dump(output, f, indent=2)
        print(f"\nWritten to {out_path}")
