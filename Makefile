PYTHON ?= python3
PANELS = run decision_cases platform_cases governance_cases library_cases checkpoint_cases learning_cases guardrail_cases http_cases protocol_cases monitor_cases dataops_cases connector_cases estimator_cases pilot_cases capabilities component_profiles serverless_cases privacy_readiness independent_cases independent_v2 ticket_language lineage_cases memory_cases swarm_cases

.PHONY: test bench container verify serve dashboard
test:
	$(PYTHON) -m unittest discover -s tests -v
bench:
	@set -e; for panel in $(PANELS); do $(PYTHON) -m benchmarks.$$panel --output results; done
container:
	$(PYTHON) -m benchmarks.container_smoke --output results
dashboard:
	$(PYTHON) -m benchmarks.dashboard
verify: test bench container
	$(PYTHON) -m benchmarks.dashboard
serve:
	./manage serve
