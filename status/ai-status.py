#!/usr/bin/env python3
"""Standalone status renderer with native client hook recognition."""
import importlib.util
from pathlib import Path
import re
import subprocess

source = Path(__file__).resolve().parents[1] / "shared/renderer.py"
spec = importlib.util.spec_from_file_location("shared_renderer", str(source))
renderer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(renderer)
FIELDS = renderer.FIELDS
pane_exited = renderer.pane_exited


class Status(renderer.Status):
    entrypoint = __file__

    def permission_uses_dialog(self, payload):
        # Codex sends the rollout filename even for hook-approved commands.
        # Match its session ID without opening the transcript. Claude uses a
        # different filename for its permission hook and keeps immediate waits.
        session = payload.get("session_id")
        path = payload.get("transcript_path")
        if isinstance(session, str) and isinstance(path, str) and session:
            filename = Path(path).name
            if re.fullmatch(r"rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-"
                            + re.escape(session) + r"\.jsonl", filename):
                return True
        return super().permission_uses_dialog(payload)


def main(status_class=Status):
    renderer.main(status_class)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError):
        pass
