"""Project paths and logging."""

import logging
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROFILE_DIR = PROJECT_ROOT / "profile"
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
REPORTS_DIR = PROJECT_ROOT / "reports"
LOGS_DIR = PROJECT_ROOT / "logs"
BROWSER_PROFILE_DIR = PROJECT_ROOT / "browser_profile"
# Your skills (git-ignored). Until you create it, the example file is used so a first run works.
SKILLS_PATH = Path(os.environ.get("TAILORBIRD_SKILLS_PATH") or (
    PROFILE_DIR / "skills.json" if (PROFILE_DIR / "skills.json").exists() else PROFILE_DIR / "skills.example.json"))


def setup_logging(level: int = logging.INFO) -> None:
    LOGS_DIR.mkdir(exist_ok=True)
    root = logging.getLogger()
    if root.handlers:
        return
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.FileHandler(LOGS_DIR / "tailorbird.log")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    root.addHandler(sh)
    root.setLevel(level)
