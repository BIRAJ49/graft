PYTHON ?= python3

.PHONY: bundle-api verify-spec verify-contracts verify-db verify-directory test-api
verify-spec: verify-contracts verify-db verify-directory

verify-contracts:
	$(PYTHON) docs/contracts/bundle_openapi.py --check
	$(PYTHON) docs/contracts/verify_contracts.py

bundle-api:
	$(PYTHON) docs/contracts/bundle_openapi.py

test-api:
	@test -n "$$GRAFT_TEST_DATABASE_URL" || { echo "Set GRAFT_TEST_DATABASE_URL to a migrated, seeded disposable API database."; exit 1; }
	$(PYTHON) -m pytest

verify-db:
	@test -n "$$GRAFT_SPEC_DATABASE" || { echo "Set GRAFT_SPEC_DATABASE to a disposable PostgreSQL connection string."; exit 1; }
	@test "$$(psql -X -At "$$GRAFT_SPEC_DATABASE" -c 'SELECT current_database()')" = graft_arch_test || { echo "Use the disposable database graft_arch_test."; exit 1; }
	psql -X -v ON_ERROR_STOP=1 "$$GRAFT_SPEC_DATABASE" -f docs/schema.sql -f docs/production.sql -f docs/runtime-grants.sql -f docs/contracts/coverage-cases.sql

verify-directory:
	@test -n "$$GRAFT_SPEC_DIRECTORY_DATABASE" || { echo "Set GRAFT_SPEC_DIRECTORY_DATABASE to a separate disposable PostgreSQL connection string."; exit 1; }
	@test "$$(psql -X -At "$$GRAFT_SPEC_DIRECTORY_DATABASE" -c 'SELECT current_database()')" = graft_directory_test || { echo "Use the disposable database graft_directory_test."; exit 1; }
	psql -X -v ON_ERROR_STOP=1 "$$GRAFT_SPEC_DIRECTORY_DATABASE" -f docs/directory.sql -f docs/contracts/directory-cases.sql

# Local-only acceptance. Supply the three separate DB role URLs and pinned tool paths.
EVIDENCE ?= .graft-evidence/week2
MAVEN ?= mvn
JAVA ?= java
.PHONY: week2-enroll week2-gate
week2-enroll:
	$(PYTHON) -m services.worker.replay --enroll --output "$(EVIDENCE)" --maven "$(MAVEN)" --java "$(JAVA)"

week2-gate: verify-contracts
	$(PYTHON) -m services.worker.gate --output "$(EVIDENCE)" --maven "$(MAVEN)" --java "$(JAVA)" --test

.PHONY: console-check console-dev week3-gate
console-check:
	cd apps/console && npm run check:types && npm run build && npm test

console-dev:
	cd apps/console && npm run dev

week3-gate: verify-contracts console-check test-api
	cd apps/console && npm run test:e2e

.PHONY: week4-gate
week4-gate:
	@test "$$GRAFT_GITHUB_MODE" = recorded || { echo "Set GRAFT_GITHUB_MODE=recorded for the local gate."; exit 1; }
	@test -n "$$GRAFT_GITHUB_INGRESS_DATABASE_URL" || { echo "Set the limited ingress database URL."; exit 1; }
	$(PYTHON) -m services.worker.provider_gate --output "$(EVIDENCE)" --maven "$(MAVEN)" --java "$(JAVA)"
	$(MAKE) week3-gate

.PHONY: week5-gate
week5-gate:
	@test "$$GRAFT_ENVIRONMENT" = development || { echo "Recorded development fixtures only."; exit 1; }
	$(PYTHON) -m services.worker.provider_gate --output "$(EVIDENCE)" --maven "$(MAVEN)" --java "$(JAVA)"
	$(PYTHON) -m services.worker.workflow_gate --output "$(EVIDENCE)" --maven "$(MAVEN)" --java "$(JAVA)"
	$(MAKE) week3-gate

.PHONY: week6-gate
week6-gate:
	@test "$$GRAFT_ENVIRONMENT" = development && test "$$GRAFT_GITHUB_MODE" = recorded || { echo "Recorded development fixtures only."; exit 1; }
	@test -n "$$GRAFT_PUBLISHER_DATABASE_URL" && test -n "$$GRAFT_GITHUB_INGRESS_DATABASE_URL" || { echo "Set dedicated limited publisher and ingress database URLs."; exit 1; }
	$(PYTHON) -m services.worker.provider_gate --output "$(EVIDENCE)" --maven "$(MAVEN)" --java "$(JAVA)"
	$(PYTHON) -m services.worker.workflow_gate --output "$(EVIDENCE)" --maven "$(MAVEN)" --java "$(JAVA)"
	$(PYTHON) -m services.worker.publication_gate --output "$(EVIDENCE)" --maven "$(MAVEN)" --java "$(JAVA)"
	$(MAKE) week3-gate
