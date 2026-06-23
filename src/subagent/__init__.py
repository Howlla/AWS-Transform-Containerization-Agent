"""AWS Transform subagent wrapper package.

Thin deployment wrapper that adapts the pure-Python
``containerization_assessment`` core to the AWS Transform SDK invocation
protocol. This package depends only on the core library and the agent
SDK; the core never imports anything from here (Requirement 18.4).
"""

__all__: list[str] = []
