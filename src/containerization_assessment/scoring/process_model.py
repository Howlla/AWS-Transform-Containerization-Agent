"""Process Model dimension scorer (Requirement 3).

Scores how well a server's running processes fit the one-process-per-container
principle. The scorer classifies every process row into kernel threads, system
daemons, discovery agents, or meaningful application processes, assigns a base
score from the count of meaningful application processes, and applies the
systemd / init-as-PID-1 / all-non-root modifiers (Reqs 3.1-3.8) before clamping
to 0-100 (Req 3.9).

All thresholds, modifiers, and classification lists are transcribed directly
from ``research.md`` section 3.1.

This module is part of the pure-Python core and uses ONLY the standard library
(Requirement 18.4). It MUST NOT import ``agent_builder_sdk``, ``boto3``, or
``strands``.
"""

from __future__ import annotations

from typing import Optional

from ..models import DimensionScore, ServerRecord
from ._util import clamp

__all__ = [
    "SYSTEM_DAEMON_LIST",
    "DISCOVERY_AGENT_LIST",
    "WINDOWS_SYSTEM_PROCESS_LIST",
    "score_process_model",
]

# Linux/Unix system daemons that are part of the OS rather than the workload
# (research.md 3.1). A process whose name matches one of these is not a
# "meaningful application process".
SYSTEM_DAEMON_LIST: frozenset[str] = frozenset(
    {
        "init",
        "systemd",
        "sshd",
        "getty",
        "agetty",
        "cron",
        "crond",
        "rsyslogd",
        "systemd-journald",
        "systemd-logind",
        "systemd-udevd",
        "dbus-daemon",
        "polkitd",
        "chronyd",
        "ntpd",
        "irqbalance",
        "auditd",
        "(sd-pam)",
        "login",
    }
)

# Discovery / management agents and the discovery tooling itself (research.md
# 3.1). These are artifacts of the discovery scan or host management, not the
# workload, so they are excluded from the meaningful-application count.
DISCOVERY_AGENT_LIST: frozenset[str] = frozenset(
    {
        "timeout",  # discovery commands are wrapped in `timeout ...`
        "ps",  # the discovery scan enumerates processes with `ps`
        "amazon-ssm-agent",
        "ssm-agent-worker",
        "chronicled",
        "vmtoolsd",
        "vgauthservice",
        "hv_kvp_daemon",
        "hv_vss_daemon",
        "hv_fcopy_daemon",
    }
)

# Windows OS processes (research.md 3.1). Treated as system processes: they are
# part of the operating system, not the workload.
WINDOWS_SYSTEM_PROCESS_LIST: frozenset[str] = frozenset(
    {
        "svchost",
        "csrss",
        "wininit",
        "winlogon",
        "fontdrvhost",
        "conhost",
        "wmiprvse",
        "winrshost",
        "system",
        "smss",
        "lsass",
        "services",
        "dwm",
    }
)

# Process-user values that count as privileged (i.e. NOT non-root), compared
# case-insensitively (Req 3.8).
_ROOT_USERS: frozenset[str] = frozenset({"root", "system"})


def _get(row: dict, *candidates: str) -> Optional[str]:
    """Return the first present value among ``candidates`` from a raw row.

    Process rows are raw CSV dicts whose header keys may differ in case or use
    spaces instead of underscores. Lookup is tolerant: keys are normalized
    (stripped, lower-cased, spaces -> underscores) before comparison.
    """

    normalized = {
        k.strip().lower().replace(" ", "_"): v
        for k, v in row.items()
        if isinstance(k, str)
    }
    for candidate in candidates:
        value = normalized.get(candidate)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return None


def _process_name(row: dict) -> str:
    """Return the (lower-cased) process name for classification, or ``""``."""

    name = _get(row, "process_name", "name")
    return name.lower() if name is not None else ""


def _is_kernel_thread(name: str) -> bool:
    """Kernel threads are reported bracketed, e.g. ``[kworker/0:1]``."""

    return name.startswith("[")


def _is_system_daemon(name: str) -> bool:
    return name in SYSTEM_DAEMON_LIST or name in WINDOWS_SYSTEM_PROCESS_LIST


def _is_discovery_agent(name: str) -> bool:
    return name in DISCOVERY_AGENT_LIST


def _is_meaningful_app(row: dict) -> bool:
    """A process is a meaningful application process when it is not a kernel
    thread, not a system daemon, and not a discovery agent (research.md 3.1)."""

    name = _process_name(row)
    if name == "":
        # An unnamed process row carries no classification signal; treat it as
        # not meaningful so it neither inflates nor blocks the app count.
        return False
    if _is_kernel_thread(name):
        return False
    if _is_system_daemon(name):
        return False
    if _is_discovery_agent(name):
        return False
    return True


def _has_systemd_dependency(processes: list[dict]) -> bool:
    """True when a ``systemd`` process is present (Req 3.6)."""

    return any(_process_name(p) == "systemd" for p in processes)


def _has_init_as_pid1(processes: list[dict]) -> bool:
    """True when PID 1 is ``init`` or ``systemd`` (Req 3.7)."""

    for p in processes:
        pid = _get(p, "process_id", "pid")
        if pid is not None and pid == "1":
            if _process_name(p) in ("init", "systemd"):
                return True
    return False


def _all_run_as_nonroot(meaningful_apps: list[dict]) -> bool:
    """True when every meaningful app process runs as a non-root user (Req 3.8).

    Vacuously false when there are no meaningful application processes: the +5
    security bonus rewards running the workload's own processes unprivileged,
    so it does not apply when there is no workload process to secure.
    """

    if not meaningful_apps:
        return False
    for p in meaningful_apps:
        user = _get(p, "process_user", "user")
        if user is None:
            # An unknown user cannot be confirmed non-root.
            return False
        if user.lower() in _ROOT_USERS:
            return False
    return True


def score_process_model(record: ServerRecord) -> Optional[DimensionScore]:
    """Score the Process Model dimension for one server (Requirement 3).

    Returns ``None`` only when the server has no process data at all (Req 17.2);
    a server that has process rows but no meaningful application processes still
    receives a score.
    """

    processes = record.processes
    # Req 17.2: the dimension is unscorable only when process input is entirely
    # absent for this server. Process rows that are all system/kernel/discovery
    # noise are still scorable (zero meaningful apps).
    if not processes:
        return None

    meaningful_apps = [p for p in processes if _is_meaningful_app(p)]
    app_count = len(meaningful_apps)

    # Step 3: base score from the meaningful-application-process count
    # (Reqs 3.2-3.5). The bucket chain mirrors research.md 3.1 exactly; a count
    # of zero falls into the "two or three" branch (<= 3) as in the framework.
    if app_count == 1:
        base_score = 95
    elif app_count <= 3:
        base_score = 75
    elif app_count <= 5:
        base_score = 55
    else:
        base_score = 30

    evidence: list[str] = [
        f"{len(processes)} process row(s) observed",
        f"{app_count} meaningful application process(es)",
    ]

    # Step 4: modifiers (Reqs 3.6-3.8).
    score = base_score
    modifiers: list[str] = []

    if _has_systemd_dependency(processes):
        score -= 20
        modifiers.append("systemd dependency detected (-20)")
    if _has_init_as_pid1(processes):
        score -= 10
        modifiers.append("init/systemd running as PID 1 (-10, needs tini/dumb-init)")
    if _all_run_as_nonroot(meaningful_apps):
        score += 5
        modifiers.append("all application processes run non-root (+5)")

    evidence.extend(modifiers)

    final_score = clamp(score, 0, 100)

    if app_count == 1:
        finding = "Single application process — fits the one-process-per-container model"
    elif app_count == 0:
        finding = (
            "No meaningful application process detected — only system, kernel, "
            "or discovery processes present"
        )
    elif app_count <= 3:
        finding = (
            f"{app_count} application processes — adoptable with a supervisord pattern"
        )
    elif app_count <= 5:
        finding = f"{app_count} application processes — needs decomposition planning"
    else:
        finding = (
            f"{app_count} application processes — complex multi-process workload, "
            "hard to containerize"
        )

    return DimensionScore(score=final_score, finding=finding, evidence=evidence)
