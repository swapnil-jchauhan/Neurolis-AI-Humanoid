"""`python listen.py` must work whichever Python that is: hand over to the project's own .venv, where the right versions live."""

import subprocess
import sys
from pathlib import Path


def hand_over():
    here = Path(__file__).parent
    own = here / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if sys.prefix != sys.base_prefix or not own.exists():       # already in a venv, or there is none to use
        return
    child = subprocess.Popen([str(own), *sys.argv])
    while True:
        try:
            sys.exit(child.wait())
        except KeyboardInterrupt:                               # Ctrl+C reaches the child too: let it close down properly
            pass
