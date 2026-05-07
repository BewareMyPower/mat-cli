---
name: group-metadata-offsets
description: Dump committed offsets from an io.streamnative.pulsar.handlers.kop.coordinator.group.GroupMetadata object in a MAT heap dump using the inspect-object command and a bundled Python helper script.
license: Apache-2.0
compatibility: opencode
metadata:
  mat-cli: required
---

## Overview

This skill helps you extract committed consumer group offsets from a heap dump containing `io.streamnative.pulsar.handlers.kop.coordinator.group.GroupMetadata` objects.

The offsets map is keyed by `TopicPartition` and valued by `CommitRecordMetadataAndOffset` (containing the offset, commit/expire timestamps, and the `appendedPosition` entry id which identifies the offset commit record in the offsets topic itself).

## Finding GroupMetadata Objects

List all `GroupMetadata` instances to find the group you need:

```bash
mat-cli instances <heap-file> --class "io.streamnative.pulsar.handlers.kop.coordinator.group.GroupMetadata"
```

Note the object address of your target group.

## Inspecting the offsets HashMap

The `offsets` field on `GroupMetadata` is a `HashMap<TopicPartition, CommitRecordMetadataAndOffset>`.

```bash
mat-cli inspect-object <heap-file> --object <group-addr> --field-paths offsets
```

The hash map's `table` array stores entries as `HashMap$Node[]`. Some bins may have collision chains (`next` pointers). For HashMap entries stored as `TreeNode` (red-black tree), the `next` chain still links all nodes.

## Automated Offset Dump

The bundled script `dump_offsets.py` handles all the traversal — extracting keys, values, and following `next`-chain entries — and produces structured JSON.

### Usage

```bash
# Set MAT_CLI to your mat-cli binary if not on PATH
export MAT_CLI=/path/to/mat-cli

python3 .opencode/skills/group-metadata-offsets/dump_offsets.py \
  <heap-file> \
  <group-metadata-address> \
  --output /path/to/output.json
```

### Example

```bash
python3 .opencode/skills/group-metadata-offsets/dump_offsets.py \
  ~/hprof/dump.hprof \
  0x727819230 \
  --output /tmp/group_offsets.json
```

### Output Format

The script prints a table to stdout and writes a JSON file with this structure (when `--output` is given):

```json
{
  "groupId": "stats.data-handler.v1",
  "offsetCount": 34,
  "offsets": [
    {
      "topic": "persistent://sports-data-platform/consumption-playbyplay/americanfootball-matchstate-v2",
      "partition": "0",
      "offset": "767246",
      "metadata": "",
      "commitTimestamp": "1777297369215",
      "expireTimestamp": "1777902169215",
      "offsetInOffsetsTopic": "4325462"
    }
  ]
}
```

Fields:
- `topic` — full topic path (including `persistent://` prefix in Pulsar/KoP)
- `partition` — partition number
- `offset` — committed consumer offset
- `metadata` — optional offset metadata string
- `commitTimestamp` — epoch millis when the offset was committed
- `expireTimestamp` — epoch millis when the offset commit expires
- `offsetInOffsetsTopic` — entry id (`appendedPosition.value.entryId`) of the offset commit record in the offsets topic; `null` if the Optional is empty

## Manual Inspection

### TopicPartition Key

```bash
mat-cli inspect-object <heap-file> --object <key-addr> \
  --field-paths topic --field-paths partition
```

### CommitRecordMetadataAndOffset Value

```bash
mat-cli inspect-object <heap-file> --object <val-addr> \
  --field-paths offsetAndMetadata.offsetMetadata.offset \
  --field-paths offsetAndMetadata.offsetMetadata.metadata \
  --field-paths offsetAndMetadata.commitTimestamp \
  --field-paths offsetAndMetadata.expireTimestamp \
  --field-paths appendedPosition.value.entryId
```

The `appendedPosition` field is a `java.util.Optional<ImmutablePositionImpl>`. If present, it contains `ledgerId` and `entryId` (the latter being the offset in the offsets topic). If the Optional is empty, `\`appendedPosition.value\`` will not resolve — handle this as a `null`.

### Related Fields on GroupMetadata

- `pendingOffsetCommits` — `HashMap` of pending (uncommitted) offsets
- `pendingTransactionalOffsetCommits` — `HashMap` of pending transactional offset commits

## HashMap Structure: Nodes, Next Chains, and TreeNodes

A `HashMap` stores entries in a `Node[] table`. When multiple keys hash to the same bin:

1. **Linked list**: nodes are chained via `next` pointers. The script follows these automatically.
2. **TreeNode** (red-black tree): used when a bin exceeds `TREEIFY_THRESHOLD=8`. `TreeNode` extends `Node` and still has `key`, `value`, and `next` fields, plus `parent`/`left`/`right` for tree traversal. The `next` chain is always maintained for iteration, so the script's approach of following `next` pointers works for both cases.

## Tips

- Always verify the class is present: `mat-cli oql <heap-file> --query "SELECT * FROM io.streamnative.pulsar.handlers.kop.coordinator.group.GroupMetadata"`
- If `offsets` is empty (`size = 0`) but you expect entries, the group may be in a `Dead` or `Empty` state — check `state` and `generationId`.
- Commit timestamps are in epoch milliseconds. Use `date -r <ms/1000>` to convert.
- The `offsetInOffsetsTopic` field identifies the record position in the `__consumer_offsets` topic (for Pulsar/KoP's internal offsets topic).
