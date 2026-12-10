# Hybrid MCP and web interface

The Factory procurement pilot gives people and assistants two views of the same request for quotation (RFQ). The human opens the responsive workspace at `/rfq`. A local MCP client uses a grant issued in that workspace. Both call the procurement core inside the existing Factory service and use its SQLite database. Synthetic supplier fixtures make the flow usable without commercial accounts or external effects.

```mermaid
flowchart LR
    Person[Buyer] --> UI[Factory web app /rfq]
    Client[Local assistant] --> MCP[Procurement MCP stdio adapter]
    UI -->|Operator identity| Core[Factory procurement core]
    MCP -->|Revocable assistant grant| Core
    Core --> DB[(RFQs, grants, approvals and audit)]
```

## Run and try it

1. Start the existing Factory with `./manage serve`. Open `http://127.0.0.1:8180/rfq`, or select **Open procurement workspace** on the home screen. On a local installation managed by the CLI, `./manage token` displays the operator credential in your private terminal.
2. Save a draft and compare the three sample quotes for its quantity. Request PO approval. The same object appears in the approval inbox. The buyer can inspect the comparison and return the request to draft.
3. For an assistant, open **Assistant access**, set a per-proposal limit, and issue a grant. Review requests require the explicit checkbox. Issuing a fresh grant rotates the previous one. Provide the grant through the MCP client's protected process environment. Keep the operator credential in the human interface.
4. Configure the local client to start `python -m interoperability.rfq_stdio` in the repository root, with `FACTORY_RFQ_GRANT` and optionally `FACTORY_ORIGIN` (default `http://127.0.0.1:8180`). This loopback transport requires the server and client bridge on the same host. The adapter rejects redirected requests.
5. Call `create_rfq_draft` with supplier `alder`, units `2` and a unique `idempotency_key`. Open the returned object link in your authenticated workspace. Repeating the same call with the same key returns the prior result. Revoke the grant and the next data call fails.

## Interface contract

| Capability | Local implementation | Hosted product requirement |
|---|---|---|
| Shared objects and quote comparison | Core-issued RFQ and approval IDs, signed object links, scoped web reads and edits, model results limited to fixture data | Managed supplier onboarding, real quotes and richer user-only widget content |
| Agent tools | Supplier search, draft creation and edits, quote comparison, approval requests and status by RFQ ID | HTTP MCP with OAuth 2.1, narrow initial scopes, authenticated assistant client identity, step-up and client compatibility tests |
| Handoff | Signed object link checked against the authenticated owner's inbox. Links confer no access. Human can inspect quote evidence and return the request | HTTPS URL-mode elicitation, completion notifications, passkey-backed approval bound to the exact action and amount |
| Controls | Revocable per-owner local grant, selectable review permission, per-proposal cap, sample supplier allowlist, per-grant call rate, retry deduplication, audit records for authenticated and revoked tool calls | Multiple simultaneous assistant grants, scoped spend ledger, notification delivery, tamper-resistant audit retention |
| Sensitive operations | No payment, signature, purchase-order issuance, supplier send or customer deletion tool on the RFQ door. Unknown tools are denied. No secret-entry fields in MCP tool schemas | Human-only approval and external execution with verified re-authentication, idempotency and reconciliation |
| Platform rollout | Responsive web and local stdio MCP | MCP Apps comparison/status widgets, directory validation, then thin native shell for push, passkeys, App Intents and Android AppFunctions |

The app deadline, authentication boundary and supplier fixtures make this a local interface pilot. The procurement rules apply to the RFQ routes. The existing Ops assistant and its demo actions have a separate interface contract. No external provider compatibility or live purchase has been certified.

The roadmap also reserves human-only screens for disputes, credential and identity checks, spend settings and reporting. Long-running work will need a core job ID, progress and completion notifications. Client-specific widgets may confirm allowlisted reversible actions once a trusted user-gesture path and associated limits exist. Open product decisions include the first hosted assistant, approval thresholds, pricing and data residency.
