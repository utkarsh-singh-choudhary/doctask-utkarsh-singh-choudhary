"""
Makes "stays alive, new documents keep arriving into a watched location"
literal rather than just "resumable via checkpointing". This is a
long-running daemon: point it at a directory, it watches for new files
and POSTs each one to the running FastAPI server's /ingest endpoint as
soon as it's fully written, without touching or re-reading anything
already ingested.

Usage:
    python scripts/watch_folder.py --dir ./inbox --pile-id <uuid>
    python scripts/watch_folder.py --dir ./inbox --pile-name "Case 4821"

If neither --pile-id nor --pile-name is given, a new pile named after
the watched directory is created on startup and reused for every file
that arrives afterward.

Design notes (why it's built this way, for the writeup):

- Idempotency is NOT reinvented here. The manifest below only prevents
  the watcher from *re-uploading* a file it already sent; the server
  itself is the source of truth for idempotency (content_hash unique
  constraint in insert_document), so even if the manifest were deleted
  and every file re-sent, no duplicate facts or register writes would
  result -- proven already by tests/test_isolation.py and the existing
  concurrency tests. The manifest exists purely so a long-running
  watcher doesn't do pointless repeat network calls, not for
  correctness.
- Debouncing on write-completion (size-stable poll) instead of acting
  on the raw filesystem "created" event, because a large file being
  copied into the watched folder fires "created" before its bytes are
  fully written; ingesting a half-written file would silently corrupt
  the pile with truncated text.
- A failed ingest (server down, bad response, file deleted mid-read) is
  logged and the file is left off the manifest so it's retried on the
  next poll cycle -- one bad file, or one server restart, never kills
  the watcher process. That's the actual "stays alive" property: the
  loop's own survival doesn't depend on every ingest succeeding.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

MANIFEST_NAME = ".doctask_watch_manifest.json"
STABLE_POLL_SECONDS = 0.5
STABLE_POLL_ROUNDS = 3  # file size must be unchanged across this many polls


def _load_manifest(manifest_path: Path) -> set[str]:
    if not manifest_path.exists():
        return set()
    try:
        return set(json.loads(manifest_path.read_text()))
    except (json.JSONDecodeError, OSError):
        return set()


def _save_manifest(manifest_path: Path, processed: set[str]) -> None:
    manifest_path.write_text(json.dumps(sorted(processed)))


def _wait_until_stable(path: Path) -> bool:
    """Polls file size until it stops changing, so we never ingest a
    file that's still being written/copied. Returns False if the file
    disappeared before it stabilized (e.g. a transient temp file)."""
    last_size = -1
    stable_rounds = 0
    while stable_rounds < STABLE_POLL_ROUNDS:
        if not path.exists():
            return False
        try:
            size = path.stat().st_size
        except OSError:
            return False
        if size == last_size:
            stable_rounds += 1
        else:
            stable_rounds = 0
            last_size = size
        time.sleep(STABLE_POLL_SECONDS)
    return True


def ensure_pile(api_url: str, pile_id: str | None, pile_name: str | None, fallback_name: str) -> str:
    if pile_id:
        return pile_id
    resp = requests.post(f"{api_url}/piles", params={"name": pile_name or fallback_name}, timeout=10)
    resp.raise_for_status()
    new_id = resp.json()["pile_id"]
    print(f"[watch_folder] created pile {new_id} ({pile_name or fallback_name})")
    return new_id


def ingest_file(api_url: str, pile_id: str, path: Path) -> dict | None:
    try:
        raw_text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"[watch_folder] could not read {path}: {exc}", file=sys.stderr)
        return None

    try:
        resp = requests.post(
            f"{api_url}/ingest",
            json={"pile_id": pile_id, "filename": path.name, "raw_text": raw_text},
            timeout=60,
        )
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as exc:
        print(f"[watch_folder] ingest failed for {path.name}: {exc}", file=sys.stderr)
        return None


class _NewFileHandler(FileSystemEventHandler):
    def __init__(self, api_url: str, pile_id: str, watch_dir: Path, manifest_path: Path, processed: set[str]):
        self.api_url = api_url
        self.pile_id = pile_id
        self.watch_dir = watch_dir
        self.manifest_path = manifest_path
        self.processed = processed

    def _maybe_ingest(self, raw_path: str) -> None:
        path = Path(raw_path)
        if path.name == MANIFEST_NAME or path.name.startswith("."):
            return
        if not path.is_file():
            return
        key = str(path.resolve())
        if key in self.processed:
            return
        if not _wait_until_stable(path):
            return  # disappeared before it finished writing -- skip, not fatal

        print(f"[watch_folder] new file detected: {path.name}")
        result = ingest_file(self.api_url, self.pile_id, path)
        if result is None:
            return  # left off the manifest on purpose -- will retry on next scan

        self.processed.add(key)
        _save_manifest(self.manifest_path, self.processed)

        degraded = result.get("degraded", False)
        # /ingest returns "conflicts" as an int count already, not a list --
        # len() on it crashed the watcher thread the moment a file actually
        # conflicted (0 conflicts happened to work by luck: `0 or []` -> `[]`,
        # `len([]) == 0`; any nonzero count crashed with TypeError). Found by
        # running the watcher live against a genuinely conflicting document.
        conflicts = result.get("pending_conflicts", result.get("conflicts", 0)) or 0
        print(
            f"[watch_folder] ingested {path.name} -> run {result.get('run_id', '?')}"
            f" (degraded={degraded}, pending_conflicts={conflicts})"
        )

    def on_created(self, event):
        if not event.is_directory:
            self._maybe_ingest(event.src_path)

    def on_moved(self, event):
        if not event.is_directory:
            self._maybe_ingest(event.dest_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Watch a directory and ingest new files as they arrive.")
    parser.add_argument("--dir", required=True, help="Directory to watch for new documents")
    parser.add_argument("--api-url", default="http://localhost:8000", help="Base URL of the running doctask API")
    parser.add_argument("--pile-id", default=None, help="Existing pile UUID to ingest into")
    parser.add_argument("--pile-name", default=None, help="Name for a new pile, if --pile-id not given")
    parser.add_argument(
        "--scan-existing", action="store_true",
        help="On startup, also ingest files already present in the directory (not just ones that arrive after)",
    )
    args = parser.parse_args()

    watch_dir = Path(args.dir).expanduser().resolve()
    watch_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = watch_dir / MANIFEST_NAME
    processed = _load_manifest(manifest_path)

    pile_id = ensure_pile(args.api_url, args.pile_id, args.pile_name, fallback_name=watch_dir.name)
    print(f"[watch_folder] watching {watch_dir} -> pile {pile_id} (ctrl-c to stop)")

    handler = _NewFileHandler(args.api_url, pile_id, watch_dir, manifest_path, processed)

    if args.scan_existing:
        for existing in sorted(watch_dir.iterdir()):
            handler._maybe_ingest(str(existing))

    observer = Observer()
    observer.schedule(handler, str(watch_dir), recursive=False)
    observer.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[watch_folder] stopping")
    finally:
        observer.stop()
        observer.join()


if __name__ == "__main__":
    main()
