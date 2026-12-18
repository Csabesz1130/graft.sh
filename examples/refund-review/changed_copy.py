"""Write a negative control to stdout, leaving the signed file untouched."""

import json
import sys
from pathlib import Path

events = json.loads(Path(sys.argv[1]).read_bytes())
events[-1]["body"]["timestamp"] += 1
sys.stdout.buffer.write(json.dumps(events, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
