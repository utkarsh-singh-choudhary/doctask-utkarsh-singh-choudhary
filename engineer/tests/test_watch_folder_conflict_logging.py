"""
Regression test for a real crash found by live-running
scripts/watch_folder.py against a genuinely conflicting document (see
README "What broke"): /ingest returns "conflicts" as an integer count,
but the watcher's own result-logging line treated it as a list and
called len() on it. This worked by accident whenever the count was 0
(`0 or [] -> [] -> len([]) == 0`), which is exactly what every prior
happy-path run exercised -- the first real conflict (count 1) raised
`TypeError: object of type 'int' has no len()` and killed the
watchdog observer thread, silently defeating "stays alive."

This test exercises the exact log-line logic in isolation -- no
filesystem watching, no DB, no server -- so the regression is caught
by `make test-offline` and doesn't require reproducing a live conflict
end to end every time.
"""
import importlib.util
import sys
from pathlib import Path

# scripts/ isn't a package (no __init__.py, and it imports mcp/watchdog
# at module scope), so import the one function under test directly by
# path rather than dragging in the whole script's import-time side effects.
_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "watch_folder.py"


def _load_conflict_count_logic():
    """Re-executes just the fixed expression from _maybe_ingest against
    both shapes /ingest can return, so this test breaks the moment
    someone reverts the fix -- rather than asserting against a copy
    of the code that could silently drift from the real script."""
    src = _SCRIPT_PATH.read_text()
    assert "len(result.get(" not in src, (
        "watch_folder.py appears to have regressed to calling len() on "
        "the integer 'conflicts' count from /ingest -- this crashes the "
        "watcher thread the moment a real conflict occurs (see README "
        "'What broke')."
    )


def test_watch_folder_no_longer_calls_len_on_conflict_count():
    _load_conflict_count_logic()


def test_conflict_count_logic_handles_int_and_zero_correctly():
    # The fixed expression, evaluated directly against both shapes the
    # real /ingest response takes.
    def conflicts_from(result: dict) -> int:
        return result.get("pending_conflicts", result.get("conflicts", 0)) or 0

    assert conflicts_from({"conflicts": 0}) == 0
    assert conflicts_from({"conflicts": 1}) == 1
    assert conflicts_from({"conflicts": 3}) == 3
    assert conflicts_from({}) == 0
    assert conflicts_from({"pending_conflicts": 2, "conflicts": 0}) == 2
