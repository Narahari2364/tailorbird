"""Tests run against fixed fixtures, never your own profile or config files."""

import os
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
os.environ["TAILORBIRD_SKILLS_PATH"] = str(FIXTURES / "skills.json")
os.environ["TAILORBIRD_TARGETS_PATH"] = str(FIXTURES / "targets.json")
