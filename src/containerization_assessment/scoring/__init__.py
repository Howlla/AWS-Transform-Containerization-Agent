"""Scoring engine subpackage.

Houses the five pure-function dimension scorers (process model, storage
statefulness, resource utilization, network dependencies, OS
compatibility) and the composite/gate/classification logic. Each scorer
is a pure function over a ``ServerRecord`` and is independently testable.
"""

__all__: list[str] = []
