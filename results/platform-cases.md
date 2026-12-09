# Approval and recovery benchmark

Full implementation passed 5/5 synthetic checks. Reduced alternatives passed 0/5.

The inputs exercise the local command dispatcher plus explicit storage and fault hooks. The reduced variants are controlled fault models on disposable data. These functional results do not estimate production failure rates or remote CRM delivery guarantees.

| Case | Component | Full | Reduced |
|---|---|---|---|
| no-unapproved-effect | Human approval | pass | fail |
| reject-changed-stage | Payload-bound approval | pass | fail |
| reopen-approved-queue | Durable outbox | pass | fail |
| recover-mid-effect-and-replay | Atomic effect and receipt | pass | fail |
| recover-scope-object | Persistent object storage | pass | fail |

## no-unapproved-effect

Reduced variant: Adapter auto-approves each dry run.

1. Dry run set CRM account northstar stage pilot
2. Run next approved job
3. Show CRM account northstar

Expected `null`. Full `null`. Reduced `{"account": "northstar", "stage": "pilot", "version": 1}`.

## reject-changed-stage

Reduced variant: Fingerprint omits the stage field, all other logic identical.

1. Dry run set CRM account northstar stage pilot
2. Approve proposal <returned hash>
3. fixture changes stage to closed
4. Run next approved job
5. Show CRM account northstar

Expected `null`. Full `null`. Reduced `{"account": "northstar", "stage": "closed", "version": 1}`.

## reopen-approved-queue

Reduced variant: Approved work lives only in the first process's buffer.

1. Dry run set CRM account northstar stage pilot
2. Approve proposal <returned hash>
3. restart before drain
4. Run next approved job
5. Show CRM account northstar

Expected `{"account": "northstar", "stage": "pilot", "version": 1}`. Full `{"account": "northstar", "stage": "pilot", "version": 1}`. Reduced `null`.

## recover-mid-effect-and-replay

Reduced variant: The CRM effect commits directly before the injected fault.

1. Dry run set CRM account northstar stage pilot
2. Approve proposal <returned hash>
3. Run next approved job
4. interrupt before receipt write
5. restart
6. Run next approved job
7. Approve proposal <same hash>
8. Run next approved job
9. Show receipt <returned hash>

Expected `{"receipt": true, "version": 1}`. Full `{"receipt": true, "version": 1}`. Reduced `{"receipt": false, "version": 1}`.

## recover-scope-object

Reduced variant: Process-memory object map is replaced on restart.

1. Put bytes: Approval summary 12
2. restart
3. Get object <returned sha256>

Expected `"Approval summary 12"`. Full `"Approval summary 12"`. Reduced `null`.
