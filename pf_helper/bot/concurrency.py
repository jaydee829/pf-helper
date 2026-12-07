"""How many /ask questions the bot answers at once, sized from the memory it has.

Each /ask on the Claude provider starts a CLI subprocess. On a small machine a handful
of those at once exhausts memory, so the bot caps how many run together and the rest
wait their turn. Standard library only, and no assumption about where the bot is hosted.
"""

from __future__ import annotations

from pathlib import Path

SETTING = "PF_HELPER_ASK_CONCURRENCY"

_MIB = 1024 * 1024

# Left for the bot itself: the Python process with discord.py, the SQLite page caches
# and the worker threads.
RESERVE_MIB = 150
# The Claude provider starts one CLI subprocess per question, about 250 MiB resident,
# plus headroom for the pipe buffers and the conversation held on the bot's side.
CLAUDE_PER_ASK_MIB = 300
# An API-key provider starts no process. A question costs one HTTPS client with its own
# TLS context (the CA bundle is parsed per client, several MiB) and a conversation of at
# most six turns of tool results, each a handful of rules entries. That measures in the
# low tens of MiB at worst; 25 keeps the estimate on the safe side.
API_PER_ASK_MIB = 25
MIN_CAP = 1
# More than this in flight helps nobody: the provider's own rate limit becomes the limit.
MAX_CAP = 8
# Where memory cannot be read (Windows, macOS): typically an owner's desktop, with room.
FALLBACK_CAP = 2


def per_ask_mib(provider: str) -> int:
    """Estimated memory one in-flight /ask costs with this provider, in MiB."""
    return CLAUDE_PER_ASK_MIB if provider == "claude-sdk" else API_PER_ASK_MIB


def size_ask_concurrency(
    setting: str | int | None,
    *,
    per_ask_mib: int,
    cgroup_limit_bytes: int | None,
    mem_available_bytes: int | None,
) -> tuple[int, str]:
    """Decide the /ask concurrency cap from the setting and the memory readings.

    Args:
        setting: A positive integer, or "auto" (also None or empty) to size from memory.
        per_ask_mib: Estimated memory one in-flight /ask costs, in MiB.
        cgroup_limit_bytes: The container's memory limit, or None when there is none.
        mem_available_bytes: Memory available on the machine, or None when unknown.
            When both are given, the smaller is used.

    Returns:
        The cap, and a sentence saying how it was reached (for the start-up log).

    Raises:
        ValueError: The setting is neither "auto" nor a positive integer.
    """
    text = "" if setting is None else str(setting).strip().lower()
    if text and text != "auto":
        # isdecimal, not int(): int() would also take "+3", "1_0" and True.
        if isinstance(setting, bool) or not text.isdecimal() or int(text) < 1:
            raise ValueError(
                f"{SETTING} (or [ask] concurrency) must be a positive whole number or "
                f"'auto', not {setting!r}."
            )
        return int(text), f"set by {SETTING}"

    # A limit says what the process may use, not what the machine has free, so when
    # both are known the smaller one is what the bot can count on. A tie goes to the limit.
    readings = [
        (bytes_ // _MIB, name)
        for bytes_, name in (
            (cgroup_limit_bytes, "container memory limit"),
            (mem_available_bytes, "available memory"),
        )
        if bytes_ is not None
    ]
    if not readings:
        return FALLBACK_CAP, f"auto: memory could not be read, so the default {FALLBACK_CAP}"
    (memory_mib, source), *others = sorted(readings, key=lambda reading: reading[0])
    basis = f"{source} {memory_mib} MiB"
    for other_mib, other in others:
        relation = "equal to" if other_mib == memory_mib else "smaller than"
        basis += f" ({relation} the {other} of {other_mib} MiB)"

    cap = max(MIN_CAP, min(MAX_CAP, (memory_mib - RESERVE_MIB) // per_ask_mib))
    return cap, (
        f"auto: {basis}, less {RESERVE_MIB} MiB for the bot, "
        f"at {per_ask_mib} MiB per question, kept within {MIN_CAP}..{MAX_CAP}"
    )


def read_mem_available(meminfo: Path = Path("/proc/meminfo")) -> int | None:
    """Memory available on the machine in bytes, or None where it cannot be read."""
    try:
        for line in meminfo.read_text(encoding="ascii", errors="replace").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024  # the kernel reports kB
    except (OSError, ValueError, IndexError):
        pass
    return None


def read_cgroup_memory_limit(
    proc_cgroup: Path = Path("/proc/self/cgroup"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> int | None:
    """The cgroup v2 memory limit that applies to this process in bytes, or None.

    A limit can sit on the process's own cgroup or on any cgroup above it (a container
    sees its own as the root; a service manager puts it on the service). The tightest
    one on the way up is the one that applies.
    """
    try:
        lines = proc_cgroup.read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return None
    # cgroup v2 is the single line "0::<path>"; v1 lists numbered controllers instead.
    own = next((line[3:] for line in lines if line.startswith("0::")), None)
    if own is None:
        return None
    parts = [p for p in own.split("/") if p]
    if ".." in parts:
        return None
    limits: list[int] = []
    for depth in range(len(parts), -1, -1):
        try:
            value = cgroup_root.joinpath(*parts[:depth], "memory.max").read_text().strip()
        except OSError:
            continue  # the root cgroup has no memory.max outside a container
        if value.isdecimal():  # "max" means no limit at this level
            limits.append(int(value))
    return min(limits, default=None)


def ask_concurrency(setting: str | int | None, provider: str) -> tuple[int, str]:
    """Size the /ask cap for this machine. See `size_ask_concurrency`.

    Raises:
        ValueError: The setting is neither "auto" nor a positive integer.
    """
    return size_ask_concurrency(
        setting,
        per_ask_mib=per_ask_mib(provider),
        cgroup_limit_bytes=read_cgroup_memory_limit(),
        mem_available_bytes=read_mem_available(),
    )
