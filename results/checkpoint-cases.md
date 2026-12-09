# State after container replacement

Each pair sends the same authenticated commands through the ASGI app, replaces its private filesystem, and reads the result. The local volume double makes only committed files visible to the replacement. Times cover the entire case on this machine. Modal storage and cold starts were not measured.

| Case | Checkpoint | Ephemeral | Committed bundle | Writes |
|---|---|---|---:|---:|
| remember-after-container-replacement | pass | fail | 110656 B | 2 |
| approved-queue-and-receipt-after-replacement | pass | fail | 110656 B | 4 |
| public-handbook-negative-control | pass | pass | 110656 B | 2 |

## remember-after-container-replacement

1. Remember my region is York
2. restart
3. What is my region?

With persistence — Your saved region is York.

With ephemeral storage — I have no saved region for you.

## approved-queue-and-receipt-after-replacement

1. Dry run set CRM account northstar stage pilot
2. Approve proposal <hash>
3. restart
4. Run next approved job
5. Show receipt <hash>

With persistence — {"account":"northstar","operation":"crm.set_stage.v1","proposal":"4137473e6e2467cc410d80087a74021652f9ea38714a67da5f3d2b26ffc99902","stage":"pilot","version":1}

With ephemeral storage — Receipt unavailable.

## public-handbook-negative-control

1. Who owns Orion?
2. restart
3. Who owns Orion?

With persistence — Tamsin Calder handles escalation for the release team.

With ephemeral storage — Tamsin Calder handles escalation for the release team.

## Deployment limits

Use one deployment, one writer, one input at a time, a dedicated pre-created Volume and recreate rollouts. A generation comparison can detect an observed conflict. An overlapping writer can still race the check, so exclusive ownership must hold across releases. Each successful POST copies both SQLite databases and commits an 8 MiB maximum bundle. A failed or uncertain commit returns HTTP 503 and blocks that process until restart. Check the receipt before replaying a command. This option has no automatic failover, independent disaster-recovery copy or billing enforcement. An allocated Volume can incur storage charges at zero running containers.
