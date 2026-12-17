"""Resolve a runner-owned administrative installation from protected main only."""

import argparse
import os
from pathlib import Path


def installation(checkout, *, attach=False):
    default = Path.home() / "Projects/Airflow-Management/.local"
    source = Path(os.environ.get("AIRFLOW_MANAGEMENT_STATE_DIR", default))
    if not source.is_absolute() or any(c in str(source) for c in "\n\r"):
        raise ValueError("An absolute administrative state directory is required")
    state = source.resolve(strict=True)
    if any(c in str(state) for c in "\n\r"):
        raise ValueError("Invalid resolved state directory")
    metadata = state.stat()
    if not state.is_dir() or metadata.st_uid != os.getuid() or metadata.st_mode & 0o022:
        raise ValueError(
            "Administrative state must be owned by this runner and protected from writes"
        )
    python = state / "tools/bin/python"
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError("Missing administrative Python environment")
    if attach:
        target = checkout / ".local"
        if target.is_symlink():
            if target.resolve(strict=True) != state:
                raise ValueError("Unexpected administrative state link")
        elif target.exists():
            raise ValueError("Refuse to replace an existing state directory")
        else:
            target.symlink_to(state, target_is_directory=True)
    return python


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--attach", action="store_true")
    python = installation(Path.cwd(), attach=parser.parse_args().attach)
    with Path(os.environ["GITHUB_ENV"]).open("a") as stream:
        stream.write(f"MANAGER_PYTHON={python}\n")
        stream.write(f"AIRFLOW_RUNTIME_UID={os.getuid()}\n")
