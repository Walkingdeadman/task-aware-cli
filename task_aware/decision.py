"""One model call at most. A choice is advisory and never authorizes an action."""
from dataclasses import dataclass
from typing import Callable, Mapping, Tuple


@dataclass(frozen=True)
class Route:
    config: str
    options: Tuple[Tuple[str, str], ...]  # wire code and stable semantic ID

    def __post_init__(self):
        if not isinstance(self.config, str) or not self.config.strip():
            raise ValueError("missing configuration")
        if (not isinstance(self.options, tuple) or not self.options
                or any(not isinstance(pair, tuple) or len(pair) != 2 or
                       not all(isinstance(x, str) and x and x.strip() == x for x in pair)
                       for pair in self.options)):
            raise ValueError("expected nonempty code and semantic ID pairs")
        if any(len(set(column)) != len(self.options) for column in zip(*self.options)):
            raise ValueError("ambiguous codes or semantic IDs")


def decide(routes: Mapping[str, Route], domain: str, question: str,
           predict: Callable[[Route, str], str]) -> dict:
    """Only expose qualified routes. The adapter supplies its own timeout and accounting."""
    route = routes.get(domain) if isinstance(domain, str) else None
    if route is None:
        return {"choice": None, "reason": "NO_APPROVED_ROUTE"}
    if not isinstance(question, str) or not question.strip():
        return {"choice": None, "reason": "MISSING_INPUT"}
    try:
        answer = predict(route, question)
    except Exception:
        return {"choice": None, "reason": "PREDICTION_FAILED"}
    options = dict(route.options)
    if not isinstance(answer, str) or answer not in options:
        return {"choice": None, "reason": "INVALID_CHOICE"}
    return {"choice": options[answer], "config": route.config}
