"""Settings for the free local job-search agent, read from local_agent/config.toml."""
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # apply-pilot/
CONFIG_PATH = ROOT / "local_agent" / "config.toml"

DEFAULTS = {
    "model": "qwen3:14b",
    "ollama_url": "http://localhost:11434",
    "chrome_profile_dir": str(ROOT / "local_agent" / "chrome-profile"),
    "chrome_channel": "chrome",
    "headless": False,
    "min_wait_seconds": 4,
    "max_wait_seconds": 9,
    "daily_cap": 300,
    "weekly_day": "Friday",
    "examples_per_posting": 6,
    # Which judge decides each posting (The user, 2026-12-02: v3 only, to halve the model time).
    #   "v3"  = agent/run_agent.py: hard rules in Python, the model gives skills and interest scores.
    #   "old" = tools/local_llm.py: the four-part rubric, with v3 beside it as a shadow (below).
    "judge": "v3",
    # Only used when judge = "old": run the v3 judge (agent/) beside the old one. It only logs to
    # dashboard/shadow_v3_<date>.csv and never changes what gets recorded. Set shadow_v3 = false in config.toml to turn it off.
    "shadow_v3": True,
}


def load_config(path=CONFIG_PATH):
    cfg = dict(DEFAULTS)
    if Path(path).exists():
        with open(path, "rb") as f:
            cfg.update(tomllib.load(f))
    # A relative profile path is relative to apply-pilot/.
    profile = Path(cfg["chrome_profile_dir"])
    cfg["chrome_profile_dir"] = str(profile if profile.is_absolute() else ROOT / profile)
    return cfg


def screening_cmd(*args):
    """Command line for tools/screening.py, using the same Python that runs us."""
    return [sys.executable, str(ROOT / "tools" / "screening.py"), *args]
