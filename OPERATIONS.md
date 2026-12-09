# Running and releasing the mobile pilot

Use the `appkit` directory as the repository root. Edit `app.json` to choose the app features. The release validates this file, mounts the same revision into the container and points the runtime to that manifest. The sample app and its benchmarks run on a machine you already have using Python 3.12 and SQLite. A local database file survives restarts. No cloud account, model API, GPU or paid CI service is required for local verification.

## Verify a change

Run the same gates as CI from the repository root.

```sh
python3 -m unittest discover -s tests -v
python3 -m benchmarks.run --output results
python3 -m benchmarks.decision_cases --output results
python3 -m benchmarks.platform_cases --output results
python3 -m benchmarks.governance_cases --output results
python3 -m benchmarks.library_cases --output results
python3 -m benchmarks.checkpoint_cases --output results
python3 -m benchmarks.learning_cases --output results
python3 -m benchmarks.guardrail_cases --output results
python3 -m benchmarks.http_cases --output results
python3 -m benchmarks.protocol_cases --output results
python3 -m benchmarks.monitor_cases --output results
python3 -m benchmarks.dataops_cases --output results
python3 -m benchmarks.connector_cases --output results
python3 -m benchmarks.container_smoke --output results
```

The benchmark commands write reports and individual measurements to `results/`. The last command requires Docker Engine, Compose V2 and access to the base image. On GitHub every generated Markdown panel appears in the run summary. Full JSON evidence stays on the runner. The workflow requests read-only repository access, uses no artifact upload or hosted cache and does not pass release secrets to test jobs. To run the release declaration tests against the real SDK offline, install the release client first.

```sh
python3 -m venv .deploy-venv
.deploy-venv/bin/pip install -r requirements-modal.txt
.deploy-venv/bin/python -m unittest discover -s tests -p test_deploy.py -v
```

## CI and spending

On public repositories the workflow uses GitHub’s standard Ubuntu runner. On private or internal repositories CI is disabled by default. To use hardware you already operate, register a dedicated Linux self-hosted runner with Git, Python 3.12, venv support, Docker Engine and Compose V2. The CI build/health smoke test runs on public and opted-in private runners. Enable `FACTORY_SELF_HOSTED_CI=1` only for that trusted repository. Private CI runs on the default branch and ignores pull requests. A private repo without an existing eligible runner can use the local commands above. Check your GitHub plan for Actions and environment-protection availability before configuring hosted releases. [GitHub Actions billing](https://docs.github.com/en/billing/managing-billing-for-your-products/managing-billing-for-github-actions/about-billing-for-github-actions)

The Modal deployment uses free-plan credits where available. An absolute zero-out-of-pocket requirement needs an account-side enforcement setting. A Workspace Owner or Manager must check the **net spend limit** in the intended workspace is explicitly USD 0, that applicable free credits are available, and that the workspace has no paid plan subscription or other unavoidable charges. An environment compute budget alone omits invoice categories. If your plan or account cannot enforce a zero net spend limit, keep running the local app. [Modal budgets](https://modal.com/docs/guide/budgets) · [Modal pricing](https://modal.com/pricing)

## Enable a release

1. Provision a dedicated Modal environment for this demo. Create the Modal secret `factory-demo-auth` there with a high-entropy `FACTORY_API_TOKEN` (32 random bytes encoded in hex is suitable). Use Modal's dashboard or secret manager to enter the value. This bearer grants the single demo operator access to its data.
2. Protect the default GitHub branch and restrict authorized deployers. Configure the GitHub deployment environment `modal-demo-free` to allow only that branch. Use an environment reviewer where your plan supports it. Add `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` as environment secrets for a dedicated deployment identity permitted to deploy into the intended workspace. The app bearer belongs only in Modal and the operator's private password manager.
3. Set the environment variables `EXPECTED_MODAL_WORKSPACE` to the exact Modal workspace slug and `MODAL_ENVIRONMENT` to its environment name. After checking the provider-side settings, record `MODAL_NET_SPEND_LIMIT_USD=0` and `MODAL_CAP_CHECKED_ON=YYYY-MM-DD` using today's UTC date. The SDK exposes workspace identity. This implementation relies on that dated human verification for the net spend cap.
4. In **Actions → Test and release → Run workflow**, select the default branch and enable **deploy**. A release reruns the gates against the selected SHA, validates the deployment declaration with the pinned SDK, checks the active workspace, deploys with the commit SHA as the Modal tag, then requests `/healthz` once. A successful release prints the verified HTTPS URL. If the live health check fails, the workflow fails after deployment. Stop the app or release a previously tested revision.
5. Open the HTTPS URL on a phone and enter the operator token inside the app. The UI shell and `/healthz` are public. Requests from unauthenticated users can wake a container or exhaust credits. Each data route enforces the bearer. For multi-principal tests, add optional `FACTORY_PRINCIPALS_JSON` to the same Modal secret, then redeploy. Its content follows the `factory.web.read_registry` schema: an object with integer `version=1` and a `principals` list; each entry has `token_sha256` (hex digest of a high-entropy operator or viewer token), `tenant`, `app`, `user`, and `role` (`viewer` or `operator`). A replacement container validates a private copy at startup. Registry presence disables the shared-bearer fallback. Keep `FACTORY_API_TOKEN` in the named secret because the deployment schema requires it for both modes. For production use managed identity issuance, recovery and revocation.

With the same owner-approved settings and environment-secret bindings in a private shell, the local release entry point is `.deploy-venv/bin/python modal_app.py deploy`. Set `GITHUB_SHA` to the full SHA of the clean checkout that passed the gates. The script verifies the workspace and validates the SHA's format. Only the CI workflow binds the Git revision to a tested clean checkout automatically. A developer needs no Terraform or infrastructure templates. Protect approval settings and raw deployment tokens with the same rigor as billing-owner access. [Modal environments](https://modal.com/docs/guide/environments) · [Modal secrets](https://modal.com/docs/guide/secrets)

## Capacity and state

| Setting | Pilot value | Operational consequence |
|---|---:|---|
| Minimum / buffer / maximum containers | 0 / 0 / 1 | A single shared instance wakes on demand. Bursts queue once the instance is busy. |
| Requested / maximum physical CPU cores | 0.125 / 1 | Small reservation permits brief CPU bursts within the ceiling. |
| Requested / maximum memory | 128 / 256 MiB | Monitor peak RSS on target. Requests exceeding the limit can terminate the container. |
| Idle scale-down window | 2 seconds | Suits sporadic synthetic traffic. Each new burst can pay startup latency. |
| Deadline | 30 seconds | Bounds each server invocation. Remote image startup, scheduling and network time add latency. |
| Data and model calls | Container-local SQLite, CPU-only deterministic processing | The default profile has zero model API charges and no provisioned volume, database service or cron warmer. |

At idle the container pool can reach zero. The two-second value is the autoscaler's configured look-back, not a guaranteed shutdown time or warm-up estimate. Measure the first useful response after idle gaps and subsequent warm responses separately on your own endpoint. Modal bills the greater of requested and consumed resources. A checkout or SDK import cannot establish cloud latency or precise spend. [Autoscaling](https://modal.com/docs/guide/scale) · [Cold starts](https://modal.com/docs/guide/cold-start) · [Billing](https://modal.com/docs/guide/billing)

**Cloud data lifetime.** The default ephemeral profile keeps mutable records, including memory, cache, audit and operational state, in the container's temporary files. Cold starts, replacement and redeployment can reset them. Use synthetic inputs in this mode.

**Opt-in checkpoint profile.** After confirming storage is covered by the workspace's zero net-spend cap, precreate a dedicated v1 volume using `modal volume create --env "$MODAL_ENVIRONMENT" --version 1 factory-ops-demo-checkpoint`. Set protected deployment environment variable `FACTORY_STATE_MODE=checkpoint-v1` and run the release workflow. A v1 volume retains data between bursts and may consume storage credits while compute is at zero. Each replacement restores the application and governance databases to private scratch storage. A state-changing request serializes its writes and waits for the volume checkpoint before returning success. Keep a single input per container, a maximum of one container, recreate deployments, and exclusive ownership of the volume. Mounting one volume in two deployments would invalidate the single-writer assumption. SQLite itself runs only on local disk. The checkpoint profile requires volume API access in its container; the ephemeral profile restricts Modal API access.

The optional checkpoint covers process replacement under the single-writer assumption. It does not provide a replicated database, an operator-independent backup, or concurrent region failover. The release's `/healthz` smoke check alone does not prove provider-side recovery. Before accepting real data, verify an acknowledged write from the old instance after idle shutdown and controlled replacement, and exercise operator erasure. A dedicated transactional database with independently tested backups is the next step for a multi-writer production service. [Modal Volumes](https://modal.com/docs/guide/volumes)

**Stop and recover.** In the intended environment use `modal app stop --env "$MODAL_ENVIRONMENT" factory-ops-demo` to remove active service. Restore code through a reviewed revert followed by the same gated release. If a new release fails health checks, stop it while investigating. In ephemeral mode each replacement starts with fresh demo state. Reusing a checkpoint requires a schema-compatible release. Rotate the operator token in the named Modal secret and redeploy to apply it to live containers. [Modal deployments](https://modal.com/docs/guide/managing-deployments)
