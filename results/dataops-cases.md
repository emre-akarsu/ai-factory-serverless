# Data migration, connector replay and provider exit

The complete configuration passed 4/4 local cases. The reduced variants passed 1/4.

| Case | Full | Reduced |
|---|---|---|
| failed-schema-release | pass | fail |
| incremental-replay-and-deletion | pass | fail |
| provider-exit-after-interrupted-erasure | pass | fail |
| portable-memory-negative-control | pass | pass |

## failed-schema-release

Each DDL statement autocommits.

1. apply schema v1
2. ALTER TABLE dataops_streams ADD COLUMN partial_expansion INTEGER
3. SELECT * FROM deliberately_missing_relation
4. inspect columns and migration history

Observed with the full implementation — `{"partially_applied": false, "history": 1}`.

Observed with the reduced implementation — `{"partially_applied": true, "history": 1}`.

## incremental-replay-and-deletion

Add-only importer upserts even a duplicate event and skips delete events.

1. {"seq": 1, "op": "upsert", "id": "doc-7", "text": "Approved fallback is Mercury"}
2. replay the first event
3. same source object at peer tenant
4. {"seq": 2, "op": "delete", "id": "doc-7"}

Observed with the full implementation — `{"replayed_without_new_version": true, "remaining_here": 0, "remaining_peer": 1}`.

Observed with the reduced implementation — `{"replayed_without_new_version": false, "remaining_here": 1, "remaining_peer": 1}`.

## provider-exit-after-interrupted-erasure

Copy only the application SQLite file and initialize a new governance ledger.

1. Remember my region is York
2. Peer remembers Oslo
3. Record subject retirement then interrupt cleanup
4. Export and import offline
5. Check retired principal quota and memory

Observed with the full implementation — `{"retired_subject_admitted": false, "erased_value": null}`.

Observed with the reduced implementation — `{"retired_subject_admitted": true, "erased_value": "York"}`.

## portable-memory-negative-control

Copy only the application SQLite file.

1. Read peer subject's region at destination

Observed with the full implementation — `"Oslo"`.

Observed with the reduced implementation — `"Oslo"`.

## Operator commands

Stop writers before exporting and importing. Use a private directory with sufficient free space. The full-instance archive holds data from every tenant in plaintext and is bounded to 16 MiB. Transfer the trusted SHA-256 separately and encrypt the archive for transport and custody. Hardware, accounts, secret bindings, external backup files, the separately configured monitoring ledger and provider configuration require separate migration. The importer creates a fresh directory and leaves the source available for rollback until cutover.

```sh
python -m dataops migrate ./factory.sqlite
python -m dataops sync ./factory.sqlite tenant app subject wiki ./batch.json
python -m dataops export ./factory.sqlite ./instance.json
python -m dataops import ./instance.json ./replacement "$TRUSTED_SHA256"
```

Run the new app against replacement/factory.sqlite. A code rollback can use the previous binary against the expanded schema. Version history checks reject drift and unsupported down migrations. For sync, provide a JSON array from one trusted local stream, with contiguous positive sequence numbers. Replays through the current cursor skip effects. The current event retains a digest for divergence detection; older historical digests are not retained. A local edit at an upstream-owned key raises a conflict and rolls back the entire batch.
