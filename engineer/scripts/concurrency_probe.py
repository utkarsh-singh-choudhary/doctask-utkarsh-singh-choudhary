"""
Fires two /ingest calls at the same existing pile_id as close to
simultaneously as Python threading allows, against the real running
API + Postgres. Expects one 200 and one 409 (lock contention) --
or, if the first request finishes before the second's connection
even opens (a real possibility with a fast mock LLM), two 200s that
each correctly reflect a fully serialized, non-corrupted register.
Either outcome is printed so it's honest about which one happened.
"""
import sys
import threading
import time
import requests

BASE = "http://127.0.0.1:8000"
PILE_ID = sys.argv[1]

results = {}


def fire(tag, text):
    r = requests.post(f"{BASE}/ingest", json={
        "pile_id": PILE_ID, "filename": f"{tag}.txt", "raw_text": text,
    })
    results[tag] = (r.status_code, r.json())


doc_a = "Response to Request for Evidence\nBeneficiary: Priya Raman\nAnnual Salary: $170,000\n"
doc_b = "Response to Request for Evidence\nBeneficiary: Priya Raman\nAnnual Salary: $175,000\n"

t1 = threading.Thread(target=fire, args=("A", doc_a))
t2 = threading.Thread(target=fire, args=("B", doc_b))
t1.start()
t2.start()
t1.join()
t2.join()

print("Result A:", results["A"])
print("Result B:", results["B"])

statuses = sorted(r[0] for r in results.values())
if statuses == [200, 409]:
    print("OUTCOME: lock contention observed directly -- one request was refused while the other held the pile lock")
elif statuses == [200, 200]:
    print("OUTCOME: both requests completed (fast enough not to overlap) -- verifying register wasn't corrupted below")
    reg = requests.get(f"{BASE}/piles/{PILE_ID}/register").json()
    print("Register annual_salary entry:", reg.get("annual_salary"))
else:
    print("UNEXPECTED:", statuses)
