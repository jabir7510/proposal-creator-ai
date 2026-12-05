"""Imports every model module so SQLAlchemy and Alembic see the full metadata.

New modules are discovered automatically; no shared list to edit.
"""

import importlib
import pkgutil

for _info in pkgutil.iter_modules(__path__):
    if _info.name != "mixins":
        importlib.import_module(f"{__name__}.{_info.name}")
