"""Diagnosis rules.  Each rule recognises real ROS 2 wording, then checks the files."""
from . import build, launch, runtime  # noqa: F401  (importing registers the rules)
from .base import RULES  # noqa: F401
