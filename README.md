# Factory Ops

A mobile web app and reusable runtime for low-volume agentic apps. The sample operator can answer questions about a service handbook, ingest private documents, route tickets, recover a saved preference, and approve a CRM change. The runtime runs on CPU with Python 3.12 and SQLite. Its answer engine extracts cited records. A supervised local classifier routes tickets. Inference, tests and benchmarks require no model credentials.

## Procurement workspace

Open `/rfq` on the running Factory to compare sample supplier quotes, edit shared RFQs, inspect the approval inbox, and issue or revoke an assistant grant. A local MCP client can use the same core and object IDs. Purchase-order execution is gated pending verified human re-authentication. [Interface, local setup and rollout](docs/HYBRID_INTERFACE.md)

## Explore the component benchmarks

Open the [interactive dashboard](studio/benchmarks/index.html) after cloning the repository, or serve the Studio locally with `python3 -m http.server 3000 --bind 127.0.0.1 --directory studio` and visit `http://127.0.0.1:3000/benchmarks/`. Each report shows the exact inputs, expected and observed outputs, available comparisons, and scope of the experiment. The 28 components in the Studio wizard link to their reports.

| Task | Local command |
|---|---|
| Run the 59 inventory benchmarks concurrently | `python3 -m benchmarks.capabilities --output results` |
| Run all tests, ablations, HTTP/protocol trials and the Docker restart check, then rebuild the dashboard | `make verify` |
| Regenerate HTML from recorded results | `make dashboard` |

Python 3.12 and Docker with Compose are sufficient for the full local run. The component experiments use synthetic inputs. The [component guide](benchmarks/CAPABILITY_GUIDE.md) describes the public APIs and what each implementation demonstrates.

## Build a swarm

Select **Swarm** in the Studio wizard, choose the read-only evidence sources, then export the configuration. Run the exported file locally with `python3 factory_swarm.py --config swarm.json --tenant north`. The verifier can withhold the answer on conflicting evidence or an insufficient task budget. The tenant comes from the trusted CLI caller. [Design patterns and library comparison](docs/SWARM_DESIGN.md) · [Swarm benchmark](studio/benchmarks/swarm.html)

## Inspect component trade-offs

| Question | Evidence |
|---|---|
| Can a GraphRAG answer identify the upstream source and verify its exact cited bytes? | [Data lineage, source revisions and conflicting evidence](studio/benchmarks/lineage.html) |
| How much context survives eviction, expiry, restart, correction and erasure? | [Short-term conversation memory](studio/benchmarks/short-memory.html) · [Opt-in episodic memory](studio/benchmarks/episodic-memory.html) |
| How do query wording and policy intent generalize? | [First blinded cohort and post-disclosure replay](studio/benchmarks/independent.html) · [Fresh second cohort](studio/benchmarks/independent-2.html) |
| What happens while workers idle or a burst arrives? | [Local startup measurements and $20/month scenarios](studio/benchmarks/serverless.html) |
| Which enterprise controls have been exercised? | [Privacy readiness](studio/benchmarks/privacy.html) · [Signed access-token setup](docs/IDENTITY.md) |

Each inventory page includes fixture performance, the number of checked cases, a reduced comparison and a component-specific anti-pattern. Hosted tokens and charges are zero for the offline suites. Local model work, local CPU time and cost scenarios are labeled separately. Use `python3 -m benchmarks.component_profiles --output results --host-usd-per-hour 0.20` to evaluate a different assumed host rate. The optional signed-token tests require `requirements-identity.txt`.

## Run the multi-agent reference app

From the repository root, run `python3 factory_pilot.py --review approve`. Two local agents retrieve a tenant-specific retention policy, verify its source bytes and return a cited answer after the simulated reviewer approves it. Try `--tenant south` to use a second tenant's handbook, omit `--review approve` to hold the reply, or use `--budget-micro-usd 1` to test admission. The JSON output includes the decision, citation, event history and modeled cost. Each run starts with disposable local state.

## Run locally

From this directory on Linux or macOS:

```sh
./manage check
./manage serve
```

Open `http://127.0.0.1:8180`. In a second terminal run `./manage token` and enter the value in the app. The launcher generates a private operator credential and saves the database in `~/.local/share/factory-ops`. Set `--state /private/directory` on both commands to choose another instance. The port binds to loopback. [Developer deployment profile](app.json) · [Local container alternative](compose.yaml)

| Try this in the app | Behavior |
|---|---|
| `What is the Atlas recovery window?` | Extracts the 24-hour window and cites the handbook |
| `Who owns Orion?` | Traverses the owner edge and shows the two source IDs |
| `Add document redleaf: Reimbursement takes seven business days.` then `When can I get my money back?` | Searches a private document through a scoped synonym index |
| `Remember my region is Dublin` then `What is my region?` | Saves and reads a preference in the authenticated scope |
| `Classify ticket: My invoice has a duplicate charge` | Runs the advisory ticket model |
| `Plan a rollback for atlas` | Runs a bounded planning skill |
| `Estimate cost for 90 minutes at $0.20 per hour` | Calls the read-only cost tool |
| `Delegate incident P1 to triage` | Delegates to the triage specialist |
| `Dry run set CRM account northstar stage pilot` | Returns a proposed change and its digest |
| `Approve proposal <digest>` then `Run next approved job` | Queues and applies the approved change once. `Show receipt <digest>` reads the result |

Clients set an Authorization bearer and POST a JSON object with a single `prompt` field to `/v1/ask`. The server resolves app, tenant and user from the credential. Browser users enter their token in page memory. Private document commands and memory are intended for synthetic demo data on the hosted pilot. `/v1/forget` clears the active subject’s live state. Permanent retirement and restore-time erasure replay are separate operator commands. [Local SDK and bounded recovery review](client.py) · [Operator tools](admin.py) · [Protocol adapters](interoperability/README.md)

## Configure an app and release it

Keep this directory at the repository root, including `.github/`. Edit `app.json` to enable the features each app needs. Run `./manage check` before serving the profile. The profile accepts `rag`, `graph`, `vector`, `memory`, `cache`, `skills`, `mcp`, `a2a`, `decision`, `loop` and `explain`. Dependencies matter: graph and vector retrieval both require RAG. One deployment profile currently applies to every app using that deployment. Separate deployments can use different profiles. The optional credential registry maps independent principals to application and tenant scopes in one deployment. The public, synthetic handbook and approved advisory model are shared.

Run `make test` or `make verify` for the same local tests and experiments. Python, Make, local loopback access and Docker with Compose v2 are needed for the complete packaging check. The bundled evidence is a recorded run. Rerunning overwrites the generated result files. [CI workflow](.github/workflows/ci.yml) · [Experiment index](benchmarks/README.md)

The Modal release bundles the app and its profile, scales to zero containers and wakes on an incoming request. Releasing requires a trusted repo, a private Modal identity and account-side verification of the zero-out-of-pocket settings. The [operations guide](OPERATIONS.md) details free CI choices, secrets, quotas, release and rollback. Default ephemeral storage resets private state when the container is replaced. Optional single-writer checkpoints persist small state. Neither profile is qualified for multi-region production.

## Read the evidence

[Final build and benchmark report](REPORT.md) · [Detailed ablation results and exact prompts](results/report.md) · [59-capability inventory and enterprise launch gates](COVERAGE.md) · [Raw per-request results](results/runs.json)
