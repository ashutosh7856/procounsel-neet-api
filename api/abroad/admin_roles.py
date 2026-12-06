"""Who may edit study-abroad universities.

The caller's role is the ``role`` field of the Java ``admins/{email}`` doc (read-only), as for the MBA admin
endpoints (``api/mba/admin_roles.py``). ``ABROAD_ADMIN_ROLES`` (comma-separated, default ``superAdmin``) lists
the allowed roles; ``*`` allows every admin. ``superAdmin`` is always allowed. Evaluated per request, so an env
change applies without a deploy of code.
"""

from __future__ import annotations

import os

from api.auth import require_admin_roles

DEFAULT_ROLES = "superAdmin"


def abroad_roles() -> frozenset[str] | None:
    roles = {r.strip() for r in os.getenv("ABROAD_ADMIN_ROLES", DEFAULT_ROLES).split(",") if r.strip()}
    if "*" in roles:
        return None
    return frozenset(roles | {"superAdmin"})


abroad_admin = require_admin_roles(abroad_roles)
