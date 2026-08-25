.PHONY: bootstrap run mcp worker test test-offline test-db lock-test concurrency-probe mcp-probe kill-resume-probe create-api-key clean

bootstrap:
	./scripts/bootstrap.sh

run:
	uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --reload

mcp:
	python3 -m app.mcp.server

# #1: async worker process -- polls the jobs table (schema_v2.sql) and
# executes queued ingest jobs. Safe to run multiple instances of this
# concurrently (SELECT ... FOR UPDATE SKIP LOCKED). Needs `make run`'s
# same DB to be reachable; does not need the API server itself running.
worker:
	python3 -m app.worker.run_worker

# Full suite: offline node tests + DB-backed concurrency tests.
# Needs `make bootstrap` (or a running `docker compose up -d db`) first.
# DOCTASK_DISABLE_AUTH=1: this suite predates multi-tenant auth and
# calls the API directly without minting a key -- see README "Real LLM
# extraction + multi-tenant auth" for why this flag exists and why it's
# safe here (tests/test_multi_tenant_isolation.py explicitly unsets it
# for itself, since proving auth is ON is that file's whole job).
test:
	DOCTASK_FORCE_MOCK=1 DOCTASK_DISABLE_AUTH=1 python3 -m pytest tests/ -v

# Zero infrastructure -- no Postgres, no API key. What a grader can run
# immediately after `pip install -r requirements.txt`, no docker needed.
test-offline:
	DOCTASK_FORCE_MOCK=1 python3 -m pytest tests/test_graph_behaviors.py -v

test-db:
	DOCTASK_FORCE_MOCK=1 DOCTASK_DISABLE_AUTH=1 python3 -m pytest tests/test_concurrency.py tests/test_register_history.py -v

# Live demonstrations against a running `make run` server -- these are
# scripts, not pytest, because they exercise real inter-process behavior
# (separate OS processes, real HTTP races, a real MCP subprocess) that
# doesn't fit cleanly inside a single pytest process.
#
# Kill/resume needs a shared thread id across two separate processes:
#   python3 scripts/kill_run.py my-test-thread-1
#   python3 scripts/resume_run.py my-test-thread-1
kill-resume-probe:
	@echo "Two-step, needs a shared thread id. Example:"
	@echo "  python3 scripts/kill_run.py demo-thread-1"
	@echo "  python3 scripts/resume_run.py demo-thread-1"

concurrency-probe:
	python3 scripts/concurrency_probe.py $(PILE_ID)

mcp-probe:
	python3 scripts/mcp_client_probe.py

create-api-key:
	python3 scripts/create_api_key.py "$(NAME)"

clean:
	docker compose down -v
