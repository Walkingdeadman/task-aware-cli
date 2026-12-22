"""Opt-in parameter names, explicit write scopes and provenance."""
import copy
from dataclasses import dataclass, field
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class ParamSpec:
    required: Tuple[str, ...] = ()
    defaults: Dict[str, Any] = field(default_factory=dict)
    aliases: Dict[str, str] = field(default_factory=dict)
    scope: Tuple[str, ...] = ()

    def __post_init__(self):
        names = set(self.names)
        if (len(names) != len(self.names) or names.intersection(self.aliases)
                or not all(isinstance(k, str) and k.strip() and k != "dry_run"
                           for k in (*names, *self.aliases))
                or not set(self.aliases.values()).issubset(names) or not set(self.scope).issubset(names)):
            raise ValueError("invalid parameter names, aliases or scope")

    @property
    def names(self):
        return (*self.required, *self.defaults)

    def resolve(self, params, *, writing):
        values, sources = {}, {}
        for key, value in params.items():
            if key == "dry_run":
                values[key] = value
                continue
            name = self.aliases.get(key, key)
            if name not in self.names:
                raise ValueError("unknown parameter")
            if name in values and (type(values[name]) is not type(value) or values[name] != value):
                raise ValueError("conflicting aliases")
            values[name] = value
            sources[name] = "explicit"
        if not set(self.required).issubset(values):
            raise ValueError("missing required parameter")
        if writing and any(not isinstance(values.get(k), str) or not values[k].strip() for k in self.scope):
            raise ValueError("explicit write scope required")
        for name, default in self.defaults.items():
            if name not in values:
                values[name] = copy.deepcopy(default)
                sources[name] = "default"
        return values, sources
