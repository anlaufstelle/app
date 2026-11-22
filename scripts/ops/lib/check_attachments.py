"""Verify the restored attachment rows streamed by backup_attachment_rows."""

import json
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
for row in sys.stdin:
    facility, name = json.loads(row)
    if any(not isinstance(part, str) or part in ("", ".", "..") or "/" in part for part in (facility, name)):
        sys.exit(f"FEHLER: Ungueltiger Anhangpfad in core_attachment: {facility!r}/{name!r}")
    path = root / facility / name
    if not path.resolve().is_relative_to(root) or not path.is_file():
        sys.exit(f"FEHLER: Datei fuer DB-Anhang fehlt im Medien-Backup: {facility}/{name}")
