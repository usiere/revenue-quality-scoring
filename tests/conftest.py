"""Test fixtures and import path setup."""

import sys
from pathlib import Path

# Add the project root so `import app.X` works without installing the package.
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
