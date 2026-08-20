# SuperDocs Round 2 — Growth/GTM Engineer Submission

This repository is the growth-task deliverable for the SuperDocs GTM/Growth
Engineer round: Task 1 (a working outbound growth machine), Task 3 (use
cases and buyers), the assigned clip, and Task 4 scaffolding.

Collaborator: `github.com/o-kadam` (invite per the task document).

**Repository name should be `doctask-<your-name>`** when you push this to
GitHub — replace the placeholder name before creating the actual repo.

## Reviewer shortcuts

- The four audience questions (who / what today / why switch / how to find
  ten), answered directly: `notes/audience.md`, "Submission narrative"
  section at the top.
- The measurement questions (which numbers / where it leaks / what breaks
  at 10x / where humans stay in the loop / the experiment run, including
  its null result): `measurement/numbers.md`, "Summary" section at the top.

## Where everything is

| Task | Location |
|---|---|
| Task 1: the growth machine | `machine/` — see `machine/README.md` |
| Task 1, Part 1: audience research | `notes/audience.md` |
| Task 1, Part 3: the produced piece | `piece/cold_email_sequence.md` |
| Task 1, Part 4: measurement | `measurement/numbers.md` |
| Task 3: use cases and buyers | `task3-use-cases/use_cases.md` |
| Clip task script | `clip/clip_script.md` |
| Draft answers to submission questions | `questions/draft_answers.md` |
| Task 4 write-up | `task4/write_up.md` |
| Working method / assumptions log | `TASK.md`, `PROGRESS.md` |

## Quick start

```bash
cd machine
pip install -r requirements.txt --break-system-packages
./run_all.sh              # runs the machine end to end
python3 -m pytest tests/ -v   # 25 tests
python3 verify_safety.py      # independent safety check
```

See `machine/README.md` for full details.
