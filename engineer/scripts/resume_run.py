"""
Brand new Python process (new PID, fresh imports, no shared memory with
kill_run.py whatsoever) that reconnects to the same thread_id and
resumes the graph. Passing None as input tells LangGraph "don't start
fresh, continue from the last checkpoint for this thread."
"""
import os
import sys

sys.path.insert(0, "/home/claude/doctask")
os.environ["DOCTASK_FORCE_MOCK"] = "1"
os.environ["DOCTASK_DB_DSN"] = "postgresql://doctask:doctask@localhost:5432/doctask"

from psycopg_pool import ConnectionPool
from langgraph.checkpoint.postgres import PostgresSaver
from app.graph.build import build_graph

THREAD_ID = sys.argv[1]
print(f"RESUMING THREAD_ID={THREAD_ID} in PID={os.getpid()}", flush=True)

pool = ConnectionPool(conninfo=os.environ["DOCTASK_DB_DSN"], max_size=5, kwargs={"autocommit": True})
checkpointer = PostgresSaver(pool)
checkpointer.setup()
graph = build_graph(checkpointer)

config = {"configurable": {"thread_id": THREAD_ID}}

# Inspect what the checkpoint already has BEFORE we resume anything.
state_before = graph.get_state(config)
print(f"STATE_BEFORE_RESUME stage_log={[s['stage_name'] for s in state_before.values.get('stage_log', [])]}", flush=True)
print(f"STATE_BEFORE_RESUME extracted_facts_count={len(state_before.values.get('extracted_facts', []))}", flush=True)

resumed_stages = []
for chunk in graph.stream(None, config=config):  # None = resume, don't restart
    for node_name in chunk:
        resumed_stages.append(node_name)
        print(f"RESUMED_NODE={node_name}", flush=True)

final_state = graph.get_state(config)
print(f"FINAL stage_log={[s['stage_name'] for s in final_state.values.get('stage_log', [])]}", flush=True)
print(f"FINAL extracted_facts_count={len(final_state.values.get('extracted_facts', []))}", flush=True)
print(f"RESUMED_STAGES={resumed_stages}", flush=True)
