import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("bash") is None,
    reason="Host update exercises the Linux Bash/findmnt deployment contract",
)


@pytest.mark.parametrize("arguments", [[], ["Invest", "/not-mounted"]])
def test_add_destination_refuses_unmounted_paths_before_touching_docker(tmp_path, arguments):
    script = Path(__file__).resolve().parents[1] / "deploy/host/update.sh"
    docker_log = tmp_path / "docker-called"
    for name, body in {
        "findmnt": 'test "$1" != --mountpoint',
        "docker": 'touch "$TEST_DOCKER_LOG"; exit 1',
    }.items():
        command = tmp_path / name
        command.write_text(f"#!/bin/sh\n{body}\n")
        command.chmod(0o755)
    result = subprocess.run(
        ["bash", str(script), "--add-destination", *arguments],
        env=dict(
            os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", TEST_DOCKER_LOG=str(docker_log)
        ),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert not docker_log.exists()
    assert "mount" in result.stderr.lower()


def test_add_destination_lists_partitions_with_real_findmnt_flags(tmp_path):
    findmnt = shutil.which("findmnt")
    if not findmnt:
        pytest.skip("findmnt is required to verify Linux mount enumeration")
    script = Path(__file__).resolve().parents[1] / "deploy/host/update.sh"
    wrapper = tmp_path / "findmnt"
    wrapper.write_text(
        '#!/bin/sh\n"$TEST_FINDMNT" "$@" >/dev/null || exit $?\n'
        "cat <<'MOUNTS'\n"
        "/dev/nvme0n1p3 / ro,relatime\n"
        "/dev/nvme0n1p4 /media/analyst/Data\\x20Archive rw,relatime\n"
        "MOUNTS\n"
    )
    wrapper.chmod(0o755)
    result = subprocess.run(
        ["bash", str(script), "--add-destination"],
        env=dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", TEST_FINDMNT=findmnt),
        input="",
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert "1) /media/analyst/Data Archive" in result.stderr
    assert "No mounted partition was selected" in result.stderr


@pytest.mark.parametrize(
    ("interactive", "endpoint", "offers_partitions"),
    [(True, "unix:///var/run/docker.sock", True), (False, "", False), (True, "ssh://host", False)],
)
def test_plain_update_offers_only_new_writable_partitions_on_a_local_terminal(
    tmp_path, interactive, endpoint, offers_partitions
):
    terminal = shutil.which("script")
    if interactive and not terminal:
        pytest.skip("util-linux script is required for a terminal session")
    update = Path(__file__).resolve().parents[1] / "deploy/host/update.sh"
    commands = {
        "findmnt": r"""
cat <<'MOUNTS'
/dev/nvme0n1p3 / rw,relatime
/dev/nvme0n1p4 /media/analyst/Data\x20Archive rw,relatime
/dev/sdb1 /media/analyst/Evidence ro,relatime
/dev/sdc1 /media/analyst/AlreadyMounted rw,relatime
MOUNTS
""",
        "docker": """
case "$1 $2 ${4:-}" in
    'context inspect {{.Endpoints.docker.Host}}') printf '%s\n' "$TEST_DOCKER_ENDPOINT" ;;
    'container inspect {{.Id}}') echo container ;;
    'container inspect {{.Config.Image}}') echo ghcr.io/23r0534zxt/kogarasu:latest ;;
    'container inspect {{.Image}}'|'image inspect {{.Id}}') echo image ;;
    'container inspect {{range .Mounts}}{{println .Source}}{{end}}')
        printf '%s\n' /cases /plugins /media/analyst/AlreadyMounted/kogarasu-imports ;;
    'container inspect {{range .Mounts}}{{println .Destination}}{{end}}')
        printf '%s\n' /data/cases /data/plugins /data/import-destinations/AlreadyMounted ;;
    'pull --platform ghcr.io/23r0534zxt/kogarasu:latest') ;;
    *) printf 'Unexpected Docker command: %s\n' "$*" >&2; exit 99 ;;
esac
""",
    }
    for name, body in commands.items():
        command = tmp_path / name
        command.write_text(f"#!/bin/sh\n{body}\n")
        command.chmod(0o755)
    args = ["bash", str(update)]
    if interactive:
        args = [terminal, "-qec", shlex.join(args), "/dev/null"]
    result = subprocess.run(
        args,
        env=dict(
            os.environ,
            PATH=f"{tmp_path}:{os.environ['PATH']}",
            DOCKER_HOST="",
            DOCKER_CONTEXT="",
            TEST_DOCKER_ENDPOINT=endpoint,
        ),
        input="\n",
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "Kogarasu is already up to date." in output
    assert ("/media/analyst/Data Archive" in output) == offers_partitions
    assert "Evidence" not in output
    assert "AlreadyMounted" not in output


def test_update_recreates_the_existing_cpu_and_memory_limits(tmp_path):
    update = Path(__file__).resolve().parents[1] / "deploy/host/update.sh"
    docker = tmp_path / "docker"
    calls = tmp_path / "create.json"
    docker.write_text(
        f"#!{sys.executable}\n"
        + r"""import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if args[:2] == ["container", "inspect"]:
    if "--format" not in args:
        sys.exit("No previous backup")
    template = args[3]
    target = args[-1]
    values = {
        "{{.Id}}": "old-container",
        "{{.Config.Image}}": "ghcr.io/23r0534zxt/kogarasu:latest",
        "{{.Image}}": "new-image" if target == "replacement" else "old-image",
        "{{.HostConfig.NetworkMode}}": "default",
        "{{.HostConfig.AutoRemove}}": "false",
        "{{.State.Running}}": "true",
        "{{.State.Health.Status}}": "healthy",
        "{{range .Mounts}}{{println .Destination}}{{end}}": "/data/cases\n/data/plugins",
    }
    if ".HostConfig.PortBindings" in template:
        print("127.0.0.1 8080 8080/tcp")
    elif ".Config.Cmd" in template:
        print("default-command")
    elif ".HostConfig.NanoCpus" in template:
        print("1250000000|0|0|512|0-2||268435456|134217728|536870912|null")
    else:
        print(values[template])
elif args[:2] == ["image", "inspect"]:
    print("new-image" if args[3] == "{{.Id}}" else "default-command")
elif args[0] == "create":
    Path(os.environ["CREATE_ARGS"]).write_text(json.dumps(args))
    print("replacement")
else:
    assert args[0] in {"pull", "stop", "rename", "start", "rm"}, args
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    result = subprocess.run(
        ["bash", str(update)],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "CREATE_ARGS": str(calls)},
        input="",
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    assert "has been updated" in result.stdout
    args = json.loads(calls.read_text())
    for option, value in {
        "--cpus": "1.250000000",
        "--cpu-shares": "512",
        "--cpuset-cpus": "0-2",
        "--memory": "268435456",
        "--memory-reservation": "134217728",
        "--memory-swap": "536870912",
    }.items():
        assert args[args.index(option) + 1] == value


@pytest.mark.parametrize("daemon_up", [False, True])
def test_offline_rollback_handles_a_missing_relay_but_requires_docker(tmp_path, daemon_up):
    readme = Path(__file__).resolve().parents[1] / "deploy/offline/README.md"
    contents = readme.read_text(encoding="utf-8")
    begin = contents.index("set -e\ncontainers=$(docker container ls")
    block = contents[begin : contents.index("cd /chemin/vers/kogarasu-backup", begin)]
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/bash\n"
        "if [[ $1 == container ]]; then\n"
        "  [[ $DAEMON_UP == 1 ]] || exit 1\n"
        '  printf "kogarasu-offline\\nother-case\\n"\n'
        "else\n"
        '  [[ $* == "stop kogarasu-offline" ]] || exit 1\n'
        '  printf "%s\\n" "$*"\n'
        "fi\n"
    )
    docker.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", block + 'echo "Backup verification reached"'],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "DAEMON_UP": str(int(daemon_up)),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    if daemon_up:
        assert result.returncode == 0 and result.stdout.splitlines() == [
            "stop kogarasu-offline",
            "Backup verification reached",
        ]
    else:
        assert result.returncode != 0 and not result.stdout
