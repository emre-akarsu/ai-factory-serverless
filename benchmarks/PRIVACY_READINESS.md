# Privacy readiness for a local factory deployment

Run `python3 -m benchmarks.privacy_readiness --output results` in the repository root. The benchmark creates disposable synthetic identities and state. The results distinguish five executable engineering checks from six evidence requests for the people responsible for the deployment. Read their individual outcomes in [the evidence file](../results/privacy-readiness.json).

| Local control | What the benchmark observes | What needs a separate review |
|---|---|---|
| Access boundary | Four authenticated accounts cover two tenants, two apps and two subjects. Identical user identifiers across scopes recall different private values. | Device identity, external SSO, account lifecycle, operator access and production authentication configuration. |
| Evidence trace | The running assistant returns both graph sources and a verification step for an ownership question. | Suitable explanations for affected people, meaningful human review and assessment of automated decisions under applicable law. |
| Audit minimization | The request audit stores numeric or boolean metrics and the documented field names. Its step count matches the observable execution trace. | Scope identifiers remain personal data where linkable. Inspect production proxies, diagnostics, exports and log retention separately. |
| Erasure and recovery | A registered backup contains a subject before retirement. Replaying the protected ledger into a new runtime removes the subject and denies re-admission. The other three scopes retain their values. | Verify request identity, exceptions, downstream notifications and deletion deadlines. Keep a protected copy of the ledger apart from app backups. Measure provider backup expiry, including dormant copies. |
| Idle expiry | With nobody using the app, a scoped maintenance run removes expired sources, their edges and all affected subject response caches, alongside ordinarily expired cached replies. A second run reports zero. | Schedule the operation in the intended environment, monitor missed runs and set purpose-specific retention for other record classes. |

The mappings refer to the EU GDPR principles of data minimization and storage limitation, the right to erasure, privacy by design and the confidentiality and recovery of processing systems. Applicability depends on the controller, processing purpose and jurisdiction. The NIST mappings cover AI transparency measurement and organizational governance and recovery. [EU GDPR, especially Articles 5, 17, 25 and 32](https://eur-lex.europa.eu/eli/reg/2016/679/oj/eng) · [NIST AI RMF 1.0](https://doi.org/10.6028/NIST.AI.100-1) · [NIST Cybersecurity Framework 2.0](https://doi.org/10.6028/NIST.CSWP.29)

## Enforce expiry during idle time

For an existing, trusted local database, preview one tenant and app. Only a command with `--apply` commits deletions. Both commands take the cutoff from the machine's wall clock. A later application can affect rows that expired after the earlier preview.

```sh
python3 privacy_maintenance.py --db /path/to/app.sqlite --tenant north --app support
python3 privacy_maintenance.py --db /path/to/app.sqlite --tenant north --app support --apply
```

A designated service owner can schedule the second command against the single authoritative SQLite writer's filesystem and record the receipt and exit status. Choose the schedule from the maximum permitted delay after expiry. On a successful run the output gives the cutoff and matched row counts. Repeating the command at the same cutoff affects zero rows unless a writer introduced another eligible row. Run separately for each tenant and app. No schedule is installed by this release.

Library documents currently retain a 30-day expiry from their last write. Each cache row uses its recorded TTL. Removing a document invalidates the response caches in the same subject scope, since a response may derive from any document in that scope. SQLite commits the source, edge and cache deletions together. Other app and tenant entries retain their deadlines. Old databases containing only the core store can purge eligible cache entries.

The command performs logical deletion from this application database. Storage copies, database pages and journals, object stores, telemetry, memory profiles and the separate governance ledger have their own lifecycles. Define their retention and legal-hold rules before ingesting real personal data. This command has no legal-hold integration. Review the six outstanding evidence items in the benchmark with their named owners, attach dated operating evidence, and retain the decision per application. The local results support an engineering review and do not confer regulatory certification.
