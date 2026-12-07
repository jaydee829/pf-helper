"""Sizing the /ask concurrency cap. Nothing here needs a real /proc or cgroup tree."""

import pytest

from pf_helper.bot.concurrency import (
    API_PER_ASK_MIB,
    CLAUDE_PER_ASK_MIB,
    ask_concurrency,
    per_ask_mib,
    read_cgroup_memory_limit,
    read_mem_available,
    size_ask_concurrency,
)

MIB = 1024 * 1024


def _size(setting, *, cgroup=None, available=None, per_ask=CLAUDE_PER_ASK_MIB):
    return size_ask_concurrency(
        setting, per_ask_mib=per_ask, cgroup_limit_bytes=cgroup, mem_available_bytes=available
    )


@pytest.mark.parametrize("setting", ["3", " 3 ", 3])
def test_an_explicit_number_is_used_as_given(setting):
    cap, how = _size(setting, cgroup=64 * MIB, available=64 * MIB)  # memory is not consulted
    assert cap == 3 and "PF_HELPER_ASK_CONCURRENCY" in how


def test_an_explicit_number_is_not_clamped():
    assert _size("20")[0] == 20


@pytest.mark.parametrize("setting", ["auto", "AUTO", "", None])
def test_auto_under_a_container_limit_tighter_than_the_host(setting):
    # 1 GiB container on a big host: (1024 - 150) // 300 = 2
    cap, how = _size(setting, cgroup=1024 * MIB, available=64 * 1024 * MIB)
    assert cap == 2
    assert "container memory limit 1024 MiB" in how and "smaller than" in how


def test_auto_uses_available_memory_when_the_limit_is_looser_than_what_is_free():
    # A limit says what the process may use, not what the host has free.
    cap, how = _size("auto", cgroup=8 * 1024 * MIB, available=700 * MIB)
    assert cap == 1  # (700 - 150) // 300, not (8192 - 150) // 300 clamped to 8
    assert "available memory 700 MiB" in how and "smaller than" in how
    assert "container memory limit of 8192 MiB" in how  # the reading that lost is shown too


def test_auto_with_only_a_container_limit_readable():
    cap, how = _size("auto", cgroup=1024 * MIB)
    assert cap == 2 and "container memory limit 1024 MiB" in how and "smaller" not in how


def test_auto_from_available_memory_when_there_is_no_container_limit():
    # A 1 GiB VM with ~700 MiB free: (700 - 150) // 300 = 1
    cap, how = _size("auto", available=700 * MIB)
    assert cap == 1 and "available memory 700 MiB" in how and "smaller" not in how


def test_auto_falls_back_when_memory_cannot_be_read():
    cap, how = _size("auto")
    assert cap == 2 and "could not be read" in how


def test_auto_never_goes_below_one():
    assert _size("auto", available=100 * MIB)[0] == 1  # less than the reserve itself
    assert _size("auto", available=200 * MIB)[0] == 1


def test_auto_never_goes_above_eight():
    assert _size("auto", available=64 * 1024 * MIB)[0] == 8


def test_auto_allows_more_when_an_ask_costs_less():
    claude = _size("auto", available=700 * MIB, per_ask=CLAUDE_PER_ASK_MIB)[0]
    api = _size("auto", available=700 * MIB, per_ask=API_PER_ASK_MIB)[0]
    assert (claude, api) == (1, 8)


@pytest.mark.parametrize("setting", ["0", "-1", "lots", "1.5", "2x", 0, True])
def test_an_invalid_value_is_refused_naming_the_setting(setting):
    with pytest.raises(ValueError, match="PF_HELPER_ASK_CONCURRENCY"):
        _size(setting, available=700 * MIB)


def test_per_ask_cost_depends_on_whether_the_provider_spawns_a_process():
    assert per_ask_mib("claude-sdk") == CLAUDE_PER_ASK_MIB
    for provider in ("openai", "gemini", "openrouter", "ollama", "openai-compatible"):
        assert per_ask_mib(provider) == API_PER_ASK_MIB


# --- reading the machine ---


def test_mem_available_is_read_from_meminfo(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:  1000000 kB\nMemFree:  100 kB\nMemAvailable:    716800 kB\n")
    assert read_mem_available(meminfo) == 700 * MIB


@pytest.mark.parametrize("content", ["MemTotal: 1 kB\n", "MemAvailable: lots kB\n", ""])
def test_mem_available_unreadable_is_none(tmp_path, content):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(content)
    assert read_mem_available(meminfo) is None
    assert read_mem_available(tmp_path / "absent") is None  # Windows, macOS


def _cgroup(tmp_path, own_path, limits):
    """A cgroup v2 tree under tmp_path; `limits` maps a cgroup path to its memory.max text."""
    root = tmp_path / "cgroup"
    for path, value in limits.items():
        directory = root / path.strip("/")
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "memory.max").write_text(value)
    proc = tmp_path / "self-cgroup"
    proc.write_text(f"0::{own_path}\n")
    return proc, root


def test_container_limit_is_read_at_the_cgroup_root(tmp_path):
    # Inside a container the process sees its own cgroup as "/".
    proc, root = _cgroup(tmp_path, "/", {"/": f"{1024 * MIB}\n"})
    assert read_cgroup_memory_limit(proc, root) == 1024 * MIB


def test_no_container_limit_is_none(tmp_path):
    proc, root = _cgroup(tmp_path, "/", {"/": "max\n"})
    assert read_cgroup_memory_limit(proc, root) is None


def test_a_service_limit_is_found_in_the_process_own_cgroup(tmp_path):
    # A service manager's memory limit sits on the service's cgroup, not the root.
    proc, root = _cgroup(
        tmp_path, "/system.slice/bot.service", {"/system.slice/bot.service": f"{512 * MIB}\n"}
    )
    assert read_cgroup_memory_limit(proc, root) == 512 * MIB


def test_the_tightest_limit_on_the_way_up_wins(tmp_path):
    proc, root = _cgroup(
        tmp_path,
        "/system.slice/bot.service",
        {"/system.slice/bot.service": "max\n", "/system.slice": f"{256 * MIB}\n"},
    )
    assert read_cgroup_memory_limit(proc, root) == 256 * MIB


def test_cgroup_unreadable_is_none(tmp_path):
    assert read_cgroup_memory_limit(tmp_path / "absent", tmp_path) is None  # Windows, macOS
    v1 = tmp_path / "v1"
    v1.write_text("12:memory:/user.slice\n11:cpu:/\n")  # cgroup v1 has no "0::" line
    assert read_cgroup_memory_limit(v1, tmp_path) is None
    proc, root = _cgroup(tmp_path, "/../../etc", {"/": "garbage\n"})
    assert read_cgroup_memory_limit(proc, root) is None


def test_ask_concurrency_runs_on_this_machine_whatever_it_is():
    # Real readers, real platform: must give a usable cap with or without /proc.
    cap, how = ask_concurrency("auto", "claude-sdk")
    assert 1 <= cap <= 8 and how
