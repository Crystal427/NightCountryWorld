"""Local operator-only SQLite backup/restore; never accept paths over HTTP."""

import argparse
from contextlib import closing
import hashlib
import hmac
import os
from pathlib import Path
import sqlite3

from .control import SCHEMA as CONTROL_SCHEMA


def checksum(path):
    value = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def copy_database(source, destination, *, restore_hash=None):
    source = Path(source).resolve(strict=True)
    destination = Path(destination)
    if restore_hash is not None and not hmac.compare_digest(
        checksum(source), restore_hash
    ):
        raise ValueError("snapshot checksum mismatch")
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        with (
            closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader,
            closing(sqlite3.connect(destination)) as writer,
        ):
            reader.backup(writer)
            if writer.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("copy failed integrity check")
            writer.execute(
                "SELECT version FROM worlds WHERE world_id='night-country'"
            ).fetchone()
            if restore_hash is not None:
                # Previously issued bearer tokens must not become valid again on restore.
                writer.executescript(CONTROL_SCHEMA)  # Offline seeds predate control-plane setup.
                writer.execute("DELETE FROM control_tokens")
                writer.execute(
                    "INSERT OR REPLACE INTO control_flags VALUES ('paused',1)"
                )
                writer.commit()
            writer.execute("PRAGMA journal_mode=DELETE")
        return checksum(destination)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("new_destination")
    parser.add_argument(
        "--restore-sha256",
        help="verify a backup and restore it with the model circuit paused",
    )
    args = parser.parse_args()
    print(
        copy_database(
            args.source, args.new_destination, restore_hash=args.restore_sha256
        )
    )
