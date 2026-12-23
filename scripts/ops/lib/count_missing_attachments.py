"""Print how many attachments have no file below MEDIA_ROOT, never a name.

Reads the rows of backup_attachment_rows. Exit code 3 means that a row holds an
invalid path. Any other failure means that the directory could not be checked.
"""

import json
import os
import stat
import sys

rows = [json.loads(row) for row in sys.stdin]
if any(not isinstance(part, str) or part in ("", ".", "..") or "/" in part for row in rows for part in row):
    sys.exit(3)
root = os.environ.get("MEDIA_ROOT", "")
if not os.path.isabs(root):
    sys.exit(1)
missing = 0
for facility, name in rows:
    try:
        found = stat.S_ISREG(os.stat(os.path.join(root, facility, name)).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        found = False
    # Other errors, such as a missing permission, say nothing about the file.
    except OSError:
        sys.exit(1)
    missing += not found
print(missing)
