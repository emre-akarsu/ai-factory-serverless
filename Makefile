PYTHON ?= python3
PANELS = run decision_cases platform_cases governance_cases library_cases checkpoint_cases learning_cases guardrail_cases http_cases protocol_cases monitor_cases dataops_cases connector_cases

.PHONY: test bench container verify serve
test:
	$(PYTHON) -m unittest discover -s tests -v
bench:
	@set -e; for panel in $(PANELS); do $(PYTHON) -m benchmarks.$$panel --output results; done
container:
	$(PYTHON) -m benchmarks.container_smoke --output results
verify: test bench container
serve:
	./manage serve
