"""Entry point for the installed ``stowaway`` command.

The modules here import each other by plain name, so that ``python3 scripts/cli.py`` runs from a
fresh clone with nothing installed. When pip installs them as the package ``stowaway``, this puts
the package's own folder on the path first, and the same imports work.
"""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from cli import main as run

    return run()
