"""cotouch engine: profile-driven knowledge-graph verifier, watermark and query tool.

Single source of truth for every project. Projects vendor this package verbatim
(`cotouch_cli.py vendor --dest <dir>`) and keep only `_meta/project-profile.json`
plus thin wrappers. Never edit a vendored copy by hand: the gate fingerprint will
reject it until it is re-pinned with an explicit reason.
"""

__version__ = "3.10.0"
ENGINE_NAME = "cotouch"
FINGERPRINT_ALGO = "v1"
STATE_SCHEMA_VERSION = 2
PROFILE_SCHEMA_VERSION = 2
