# When to use a swarm for the mobile app portfolio

**Decision, 9 December 2026.** Start each app with a direct tool or one agent. Enable parallel readers for a request when the answer needs independent evidence sources, each reader has a small scoped assignment, and the verifier can check their outputs. Keep the number of running workers independent of the number of installed apps. Ten idle apps can share a scale-to-zero runtime where their trust boundaries permit it.

The local experiment illustrates the distinction between evidence coverage and parallel execution. For “What are the retention period and recovery window?”, both serial and parallel reads of the north handbook and runbook returned **30 days and 8 hours**, with the same two citations. The handbook-only run returned `insufficient_evidence`. Adding a conflicting archive returned `conflicting_evidence` and withheld the answer. The second source improved coverage. Concurrency produced the same answer at the same three-task budget. These small local reads establish no cloud latency or model-quality advantage. [Runnable evidence swarm](../factory_swarm.py) · [Paired swarm cases](../benchmarks/swarm_cases.py) · [Swarm benchmark report](../studio/benchmarks/swarm.html)

## Patterns and implementation choices

| Pattern | Who owns the next step | Good portfolio use | Cost or failure to measure | Available implementation and source |
|---|---|---|---|---|
| Direct tool, skill or one agent | Deterministic caller, or one agent with an approved tool catalog | One handbook lookup, calculator, classifier, or repeat cache hit | Cost per correct response and abstention on missing evidence | Existing Factory engine and tool registry. LangChain distinguishes skills loaded into one agent from separate subagents. [LangChain patterns](https://docs.langchain.com/oss/python/langchain/multi-agent/index) |
| Router and handoff | Router selects one specialist. In a handoff the recipient becomes the active agent | A ticket with a clear destination; specialist needs its own instructions or tools | Misrouting, loops, unnecessary context transfer, and loss of trace continuity | The local A2A triage adapter covers one peer. OpenAI Agents SDK distinguishes direct specialist handoffs from specialists called as tools by a manager. OpenAI’s educational Swarm repository directs production users to the Agents SDK. [Agent orchestration](https://openai.github.io/openai-agents-python/multi_agent/) · [Swarm project status](https://github.com/openai/swarm) |
| Fixed parallel readers and join | Code defines the branches and verifier | Independent handbook and runbook evidence, or read-only checks against different indexes | Queue time, duplicate work, contradictory facts and missing coverage | The local swarm uses a bounded DAG. LangGraph documents parallelization, routing, orchestrator–worker and evaluator–optimizer workflows. [LangGraph workflow guide](https://docs.langchain.com/oss/python/langgraph/workflows-agents) |
| Manager with workers as tools | Manager selects workers and synthesizes their structured findings | A high-value research request whose independent search directions are unknown initially | Token amplification, retrieval overlap, unchecked citations and unbounded spawning | The local source list is fixed. OpenAI Agents SDK and Google ADK document dynamic coordinator patterns. ADK also documents templates for parallel, sequential and loop workflows, plus graph and programmatic variants. [OpenAI patterns](https://openai.github.io/openai-agents-python/multi_agent/) · [Google ADK workflows](https://google.github.io/adk-docs/workflows/) |
| Event-driven or human-reviewed workflow | A durable workflow records state transitions and pauses for approval | CRM changes, reviewed refunds, erasure requests or model promotion | Replay after interruption, duplicate external effects, cost while waiting and invalidated consent | Factory already has separate approval, checkpoint and receipt components. CrewAI Flows document event-driven state and optional persistence. Microsoft Agent Framework documents sequential, concurrent, handoff, group chat and Magentic patterns with human-in-the-loop options. [CrewAI Flows](https://docs.crewai.com/en/concepts/flows) · [Microsoft orchestration, updated 25 August 2026](https://learn.microsoft.com/en-us/agent-framework/workflows/orchestrations/) |
| Peer collaboration or group chat | Agents exchange turns, sometimes under a manager | Open-ended synthesis after a cheaper baseline fails and there is a grounded stopping rule | Turn count, repeated assertions, error propagation and tool grants per peer | Consider an external orchestrator only after a measured need. A2A supports an opaque peer with an Agent Card, messages, tasks and artifacts. Authentication is declared separately and credentials travel via the transport. MCP exposes tools/resources/prompts; a protocol connection alone supplies neither orchestration nor authorization. [Microsoft orchestration](https://learn.microsoft.com/en-us/agent-framework/workflows/orchestrations/) · [A2A core concepts](https://a2a-protocol.org/latest/topics/key-concepts/) |

The framework entries describe the official documentation reviewed on 9 December 2026. They carry no package-version or local interoperability claim. The local swarm runs with the Factory DAG executor and synthetic tenant fixtures. No external orchestration SDK is needed for that path.

## Reference topology

```mermaid
flowchart TD
    S["Studio swarm configuration"] --> V["Validate allowed sources, step budget and deadline"]
    T["Trusted caller selects a tenant snapshot"] --> V
    V --> A{"Guard and admission"}
    A -->|admit| H["Read tenant handbook"]
    A -->|admit| R["Read tenant runbook"]
    A -->|deny| E["Return status without an answer"]
    H --> J["Verify source, digest, line, value and topic coverage"]
    R --> J
    J -->|complete and consistent| C["Answer with citations and a run receipt"]
    J -->|missing, conflicting or invalid| E
```

Open the [Studio](../studio/index.html), export the swarm configuration, and run the command below from the repository root. With no configuration file, `python factory_swarm.py` uses two sources, two concurrent workers, a three-step cap and a 2,000 ms deadline. The default topic vocabulary and source snapshots are intentionally small. Deadline checks run cooperatively at task boundaries. A production remote worker also needs a transport timeout, cancellation handling and idempotent cleanup.

```sh
python factory_swarm.py --config swarm.json --tenant north
```

| Component | Currently available locally | Production decision |
|---|---|---|
| Scope and authorization | CLI selects one trusted synthetic tenant. The separate web service supports server-side principal mapping, including optional JWT verification. | Bind a mobile request to its authenticated principal before offering a swarm endpoint. Prevent the client from selecting another tenant, source path or tool grant. [Identity integration](IDENTITY.md) |
| Routing, evidence and explainability | Whitelisted source names, declared task dependencies, configurable concurrency, exact line and digest citations, explicit conflict/abstention, observed elapsed time | Version the source snapshot and policy in the audit receipt. Measure retrieval rights and erasure across graph, cache and memory before enabling shared stores. [Local executor](../lab_control.py) · [Swarm verifier](../factory_swarm.py) |
| Side effects, learning and control | Separate Factory components for approval, persistent jobs, feedback, promotion and rollback. The evidence swarm reads local data and has no mutation capability. | Give a worker a scoped, short-lived grant for the exact action. Require approval and a replay-safe receipt for business mutations. Review offline feedback before promoting a candidate. [Component guide](../benchmarks/CAPABILITY_GUIDE.md) |
| Compute and spend | Local CPU workers, offline idle/restart observations and a scenario-based $20 monthly estimate | Track worker-seconds, external tools, tokens, storage and egress per tenant. Establish a provider-enforced account limit where supported and reconcile actual usage. Publish each app’s p95 target and test it from mobile. [Serverless model and qualification](../benchmarks/SERVERLESS_QUALIFICATION.md) |

## What the empirical studies support

- **Task structure affects the result.** Kim et al., arXiv v3 (8 April 2026), evaluated 260 configurations across six benchmarks, five architectures and three model families. Relative performance versus their single-agent baseline ranged from **+80.8% on decomposable financial reasoning to −70.0% on sequential planning**. They standardized tools, prompts and compute. These are study-specific relative changes on different tasks. An app team needs its own equal-resource baseline. [Towards a Science of Scaling Agent Systems, v3](https://arxiv.org/abs/2512.08296v3)
- **Verification and coordination can both fail.** Cemri et al., arXiv v3 (26 October 2025), describe over 1,600 annotated traces drawn from seven multi-agent frameworks. Their taxonomy, developed through analysis of 150 traces, identified 14 failure modes grouped under system design, inter-agent misalignment and task verification. Use these categories to label observed failures and choose the fix: change the task boundary, the handoff contract, or the independent acceptance check. [Why Do Multi-Agent LLM Systems Fail?, v3](https://arxiv.org/abs/2503.13657v3)
- **Breadth can pay for expensive research.** Anthropic reported a **90.2% relative improvement on its internal research evaluation** using an Opus 4 lead and Sonnet 4 subagents versus single-agent Opus 4. It also reported roughly **15× the tokens of chat interactions** for multi-agent systems in its usage data. Those figures have different baselines. They cannot be combined into a return-on-investment estimate for these apps. [Anthropic engineering report, 13 June 2025](https://www.anthropic.com/engineering/multi-agent-research-system)

## Promotion test for an app

1. **Predeclare the user outcome.** Include simple single-source queries, independent multi-source questions, missing and conflicting evidence, state-changing requests and cross-tenant negative cases. Define acceptable citation accuracy, abstentions, response latency and spend per successfully completed task before collecting the holdout.
2. **Run comparable arms.** Compare a single reader, serial multi-source retrieval and the same readers in parallel on identical snapshots, grants and budgets. For a model-based manager, add a single-agent baseline with the same model, tools and token allowance. Freeze prompts and releases. Log input, actual answer, citations, tool calls, latency and total resources for every arm.
3. **Make a per-app decision.** Retain one agent when parallel work adds cost and fails to improve the predeclared outcome. Use bounded fan-out when the improvement is reproducible and the absolute p95 and cost fit the app’s targets. For sequential, mutable workflows, test a durable state machine with approval before introducing multiple agent turns. Coordinator loops stop on acceptance, missing evidence, budget exhaustion or deadline.
4. **Control a shared fleet.** Allocate per-app quotas with a shared monthly reserve and bounded concurrency. Preserve strict namespaces for sources, caches, memory, task identifiers and credentials. Isolate a tenant on separate workers where trust requirements demand it. Queue work during spikes, cancel abandoned read-only jobs and evaluate cold and warm user latency separately. Reserve standing capacity only where measured cold starts violate an agreed objective and the reserve fits the monthly cap.
