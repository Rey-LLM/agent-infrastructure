"""Fixed operator probe only. No runtime path accepts a program for execution."""

import os
import subprocess
import sys
import time

import pytest
from agentos_server.sandbox import (
    PolicyEnforcedSandbox,
    SandboxPolicy,
    SandboxRequest,
    build_linux_bwrap_argv,
)


@pytest.mark.requires_sandbox
@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespace probe")
def test_linux_isolation_probe(tmp_path):
    if os.getuid() == 0:
        pytest.fail("Run this check as an unprivileged user")
    assert not PolicyEnforcedSandbox().status().available
    marker = tmp_path / "private"
    marker.write_text("host marker")
    probe = """
import os, resource, sys
assert not os.path.exists(sys.argv[1])
assert 'AGENTOS_PROBE' not in os.environ
assert os.getcwd() == '/tmp'
assert os.statvfs('/').f_flag & os.ST_RDONLY
assert os.statvfs('/usr/bin').f_flag & os.ST_RDONLY
assert os.statvfs('/tmp').f_blocks * os.statvfs('/tmp').f_frsize <= 16 * 1024**2
with open('scratch', 'x') as output:
    output.write('ok')
for key, parent in zip(('net', 'pid', 'mnt', 'user'), sys.argv[2:], strict=True):
    assert os.readlink('/proc/self/ns/' + key) != parent
status = dict(line.split(':', 1) for line in open('/proc/self/status') if ':' in line)
assert int(status['CapEff'], 16) == 0
assert resource.getrlimit(resource.RLIMIT_CPU)[1] == 5
assert resource.getrlimit(resource.RLIMIT_AS)[1] == 128 * 1024**2
assert resource.getrlimit(resource.RLIMIT_NPROC)[1] == 128
print('isolated')
"""
    parents = tuple(os.readlink("/proc/self/ns/" + key) for key in ("net", "pid", "mnt", "user"))
    request = SandboxRequest(
        command="/usr/bin/python3", args=("-I", "-c", probe, str(marker), *parents)
    )
    policy = SandboxPolicy()
    result = subprocess.run(
        [
            "/usr/bin/prlimit",
            f"--as={policy.max_memory_mb * 1024**2}",
            f"--cpu={policy.max_cpu_seconds}",
            "--nproc=128",
            "--core=0",
            "--",
            *build_linux_bwrap_argv(request, policy),
        ],
        env={"AGENTOS_PROBE": "must-disappear"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=policy.timeout_seconds,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "isolated"
    assert not (tmp_path / "scratch").exists()
    assert not PolicyEnforcedSandbox().status().available


@pytest.mark.requires_sandbox
@pytest.mark.skipif(sys.platform != "linux", reason="Linux namespace probe")
def test_linux_isolation_timeout_cleanup_and_bounded_output() -> None:
    """Verify timeout cancellation reaps descendant processes inside PID namespace."""
    if os.getuid() == 0:
        pytest.fail("Run this check as an unprivileged user")
    assert not PolicyEnforcedSandbox().status().available
    probe = (
        "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)']); "
        "print('spawned', flush=True); "
        "time.sleep(30)"
    )
    policy = SandboxPolicy(timeout_seconds=2, max_cpu_seconds=2)
    request = SandboxRequest(
        command="/usr/bin/python3", args=("-I", "-c", probe), timeout_seconds=2
    )
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired) as exc_info:
        subprocess.run(
            [
                "/usr/bin/prlimit",
                f"--as={policy.max_memory_mb * 1024**2}",
                f"--cpu={policy.max_cpu_seconds}",
                "--nproc=64",
                "--core=0",
                "--",
                *build_linux_bwrap_argv(request, policy),
            ],
            env={},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=1.5,
        )
    elapsed = time.monotonic() - started
    assert exc_info.value.timeout == 1.5
    assert elapsed < 10.0, f"Descendant process held pipes open for {elapsed:.2f}s"
    assert not PolicyEnforcedSandbox().status().available
