"""R724: a module imported at its first use. httpx alone is half of an idle Aurora's memory, and the core makes the
model requests."""

import importlib


class Lazy:
    """Stands for module `name`; reading, setting or deleting an attribute reaches the real one."""

    def __init__(self, name: str):
        object.__setattr__(self, "_name", name)

    @property
    def __dict__(self):
        return importlib.import_module(object.__getattribute__(self, "_name")).__dict__

    def __getattr__(self, attr):
        return getattr(importlib.import_module(object.__getattribute__(self, "_name")), attr)

    def __setattr__(self, attr, value):
        setattr(importlib.import_module(object.__getattribute__(self, "_name")), attr, value)

    def __delattr__(self, attr):
        delattr(importlib.import_module(object.__getattribute__(self, "_name")), attr)
