"""
Simulates a crash: streams the graph node-by-node and calls os._exit()
(no cleanup, no graceful shutdown) after the 'classify' node completes
but before 'extract' runs. This is a harder test than just killing a
process, because os._exit() skips atexit/finally blocks entirely --
if resumability worked only because of some cleanup handler, this
would expose it.
"""
import os
import sys
import uuid

sys.path.insert(0, "/home/claude/doctask")
os.environ["DOCTASK_FORCE_MOCK"] = "1"
os.environ["DOCTASK_DB_DSN"] = "postgresql://doctask:doctask@localhost:5432/doctask"

from psycopg_pool import ConnectionPool
from langgraph.checkpoint.postgres import PostgresSaver
from app.graph.build import build_graph

THREAD_ID = sys.argv[1] if len(sys.argv) > 1 else str(uuid.uuid4())
print(f"THREAD_ID={THREAD_ID}", flush=True)

pool = ConnectionPool(conninfo=os.environ["DOCTASK_DB_DSN"], max_size=5, kwargs={"autocommit": True})
checkpointer = PostgresSaver(pool)
checkpointer.setup()
graph = build_graph(checkpointer)

init_state = {
    "pile_id": "kill-test-pile", "run_id": "kill-test-run", "thread_id": THREAD_ID,
    "trigger": "full_ingest",
    "pending_documents": [{
        "document_id": "kill-test-doc",
        "filename": "support_letter.txt",
        "raw_text": "Letter of Support\nBeneficiary: Priya Raman\nEmployer: Acme Analytics Inc\nJob Title: Senior Data Scientist\nAnnual Salary: $145,000\nPriority Date: 2024-03-01\n",
        "content_hash": "kill-test-hash",
    }],
    "doc_classifications": [], "extracted_facts": [], "conflicts": [],
    "findings": [], "stage_log": [], "classification_confidence": 0.0,
    "needs_human_escalation": False, "retry_count": 0,
    "awaiting_approval": False, "approved_item_ids": [],
    "rejected_item_ids": [], "human_doc_type": None,
}

config = {"configurable": {"thread_id": THREAD_ID}}

completed_stages = []
for chunk in graph.stream(init_state, config=config):
    for node_name in chunk:
        completed_stages.append(node_name)
        print(f"COMPLETED_NODE={node_name}", flush=True)
        if node_name == "classify":
            print("SIMULATING HARD CRASH NOW (os._exit, no cleanup)", flush=True)
            os._exit(1)  # <-- the actual kill, not a graceful sys.exit()

# should never reach here
print("ERROR: reached end without crashing", flush=True)
