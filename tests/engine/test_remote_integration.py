"""Runs generated scripts for real with fake ssh/scp at the head of PATH:
the bash logic (env transport, fan-out, round robin, failure handling) is
exercised without any network. Linux only, like the rest of the runner."""
import os
import signal
import subprocess
import time
import uuid
from pathlib import Path
import pytest
from flower.engine.models.graph import Graph
from flower.engine.models.node import Node, NodeType, Variable
from flower.engine.execution.bash_generator import RemoteSettings, write_timestamped_bash_script

FAKE_SCP = r'''#!/bin/bash
while [[ $1 == -* ]]; do shift 2; done
src=$1; host=${2%%:*}; path=${2#*:}
[[ $host == down ]] && exit 1
mkdir -p "$FAKE_ROOT/$host$(dirname "$path")"
cp "$src" "$FAKE_ROOT/$host$path"
'''

FAKE_SSH = r'''#!/bin/bash
while [[ $1 == -* ]]; do shift 2; done
host=$1; cmd=${2//\/tmp\//$FAKE_ROOT/$host/tmp/}
FAKE_HOST=$host bash -c "$cmd"
'''

LOG = 'echo "$FAKE_HOST {}" >> "$FAKE_ROOT/log"'


def _node(name, ntype=NodeType.NOOP, **kwargs):
    return Node(id=str(uuid.uuid4()), name=name, type=ntype, **kwargs)


def _logger(name, what):
    """A bash script node appending "<fake host> <what>" to the shared log."""
    return _node(name, NodeType.SCRIPT, type_data={"language": "", "body": LOG.format(what)})


def _link(parent, *children):
    for child in children:
        child.parent = parent
        parent.children.append(child)
    return parent


@pytest.fixture
def fakes(tmp_path):
    """(flow folder, env, fake root): the fake ssh/scp at the head of PATH,
    and a flow folder whose name holds a space."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("scp", FAKE_SCP), ("ssh", FAKE_SSH)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    flow_dir = tmp_path / "mes flows"
    flow_dir.mkdir()
    root = tmp_path / "hosts"
    root.mkdir()
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", FAKE_ROOT=str(root))
    return flow_dir, env, root


@pytest.fixture
def run_flow(fakes):
    """Write `graph` as a timestamped run script, let `prepare` alter what
    was written, run it with the fakes, and return (process, fake root)."""
    flow_dir, env, root = fakes

    def run(graph, remote=None, flow_name="demo.flow", prepare=None):
        main = write_timestamped_bash_script(
            graph, flow_dir / flow_name, "20260923-120000", remote=remote
        )
        if prepare is not None:
            prepare(main)
        process = subprocess.run(
            ["bash", str(main)], env=env, cwd="/", capture_output=True, text=True, timeout=30,
        )
        return process, root

    return run


def _log(root: Path) -> list[str]:
    path = root / "log"
    return sorted(path.read_text().splitlines()) if path.exists() else []


def test_the_resolved_env_reaches_every_target_and_a_failure_stops_nothing(run_flow):
    carrier = _link(
        _node("deploy", is_remote=True, remote_targets="srv1\ndown\n$EXTRA",
              variables=[Variable(name="LOCALV", value="from carrier")]),
        _logger("work", "$GLOBALV $LOCALV"),
    )
    graph = Graph(
        roots=[carrier, _logger("after", "after")],
        variables=[Variable(name="GLOBALV", value="g"), Variable(name="EXTRA", value="srv2 srv3")],
    )
    process, root = run_flow(graph)
    assert process.returncode == 0
    assert "Remote failed on down" in process.stderr
    assert _log(root) == [
        " after", "srv1 g from carrier", "srv2 g from carrier", "srv3 g from carrier",
    ]


def test_targets_expanding_to_nothing_skip_the_block_and_the_flow_goes_on(run_flow):
    carrier = _link(_node("deploy", is_remote=True, remote_targets="$NOBODY"), _logger("w", "x"))
    process, root = run_flow(Graph(roots=[carrier, _logger("after", "after")]))
    assert process.returncode == 0
    assert _log(root) == [" after"]


def test_a_remote_loop_runs_each_iteration_once_round_robin(run_flow):
    loop = _link(
        _node("calc", NodeType.LOOP, is_remote=True, remote_targets="srv1\nsrv2",
              type_data={"index": "i", "mode": "list", "items": "a\nb\nc\nd\ne"}),
        _logger("w", "$i"),
    )
    process, root = run_flow(Graph(roots=[loop, _logger("after", "after")]))
    assert process.returncode == 0
    assert _log(root) == [" after", "srv1 a", "srv1 c", "srv1 e", "srv2 b", "srv2 d"]
    # The flow only moves on once every queue is done.
    assert (root / "log").read_text().splitlines()[-1] == " after"


def test_each_queue_of_a_remote_loop_prefixes_its_output_with_its_target(run_flow):
    loop = _link(
        _node("calc", NodeType.LOOP, is_remote=True, remote_targets="srv1\nsrv2\nsrv1",
              type_data={"index": "i", "mode": "list", "items": "a\nb\nc"}),
        _node("w", NodeType.SCRIPT, type_data={
            "language": "", "body": 'echo "out $i"; echo "err $i" >&2; printf "tail $i"'}),
    )
    process, root = run_flow(Graph(roots=[loop, _node("after")]))
    assert process.returncode == 0, process.stderr
    lines = process.stdout.splitlines()
    for prefix, item in (("[srv1#0]", "a"), ("[srv2#1]", "b"), ("[srv1#2]", "c")):
        assert f"{prefix} Remote calc -> {prefix[1:5]} (i={item})" in lines
        for text in (f"out {item}", f"err {item}", f"tail {item}"):
            assert f"{prefix} {text}" in lines
    # Every queue line is prefixed; the flow's own lines are not.
    assert lines[-1] == "Executing after"
    assert not [line for line in lines if "out " in line and not line.startswith("[")]


def test_the_same_host_listed_twice_runs_each_iteration_once(run_flow):
    loop = _link(
        _node("calc", NodeType.LOOP, is_remote=True, remote_targets="srv1\nsrv1",
              type_data={"index": "i", "mode": "list", "items": "a\nb\nc\nd"}),
        _logger("w", "$i"),
    )
    process, root = run_flow(Graph(roots=[loop]))
    assert process.returncode == 0
    assert _log(root) == ["srv1 a", "srv1 b", "srv1 c", "srv1 d"]


def test_a_remote_loop_without_target_reports_it_and_goes_on(run_flow):
    loop = _link(
        _node("calc", NodeType.LOOP, is_remote=True, remote_targets="$NOBODY",
              type_data={"index": "i", "mode": "range", "start": 1, "end": 3, "step": 1}),
        _logger("w", "$i"),
    )
    process, root = run_flow(Graph(roots=[loop, _logger("after", "after")]))
    assert process.returncode == 0
    assert "Remote calc: no target" in process.stderr
    assert _log(root) == [" after"]


def test_an_expression_is_evaluated_once_and_cleanup_empties_the_target(run_flow):
    loop = _link(
        _node("calc", NodeType.LOOP, is_remote=True, remote_targets="srv1\nsrv2",
              type_data={"index": "f", "mode": "expression",
                         "expression": 'echo x >> "$FAKE_ROOT/evals"; echo 1 2 3'}),
        _node("w", NodeType.SCRIPT, type_data={
            "language": "python",
            "body": 'import os\nopen(os.environ["FAKE_ROOT"] + "/log", "a")'
                    '.write(os.environ["f"] + "\\n")',
        }),
    )
    process, root = run_flow(
        Graph(roots=[loop]), RemoteSettings(ssh_options="-o ConnectTimeout=5", cleanup=True)
    )
    assert process.returncode == 0
    assert (root / "evals").read_text() == "x\n"
    assert _log(root) == ["1", "2", "3"]
    assert list(root.rglob("*.sh")) == []


def test_a_remote_if_runs_the_taken_branch_on_the_target(run_flow):
    check = _link(
        _node("check", NodeType.IF, is_remote=True, remote_targets="srv1",
              type_data={"condition": "1 -eq 1"}),
        _logger("yes", "yes"), _logger("no", "no"),
    )
    process, root = run_flow(Graph(roots=[check]))
    assert process.returncode == 0
    assert _log(root) == ["srv1 yes"]


def test_the_target_keeps_a_self_contained_replayable_script(run_flow):
    carrier = _link(_node("deploy", is_remote=True, remote_targets="srv1"), _logger("w", "$G"))
    process, root = run_flow(Graph(roots=[carrier], variables=[Variable(name="G", value="v")]))
    kept = root / "srv1" / "tmp" / "demo_20260923-120000.remote.deploy.sh"
    assert process.returncode == 0
    assert kept.exists()
    replay = subprocess.run(
        ["bash", str(kept)], env={"PATH": os.environ["PATH"]}, capture_output=True, text=True,
    )
    assert replay.returncode == 0
    # The replay finds G and FAKE_ROOT in the kept file alone; FAKE_HOST is
    # empty there, since only the fake ssh set it, not the calling script.
    assert _log(root) == [" v", "srv1 v"]


def test_a_flow_name_with_an_apostrophe_and_spaces_still_runs(run_flow):
    carrier = _link(_node("deploy", is_remote=True, remote_targets="srv1"), _logger("w", "ok"))
    loop = _link(
        _node("calc", NodeType.LOOP, is_remote=True, remote_targets="srv1",
              type_data={"index": "i", "mode": "list", "items": "a\nb"}),
        _logger("w", "$i"),
    )
    process, root = run_flow(Graph(roots=[carrier, loop]), flow_name="l'inventaire du mois.flow")
    assert process.returncode == 0, process.stderr
    assert _log(root) == ["srv1 a", "srv1 b", "srv1 ok"]


def test_a_missing_sub_script_is_reported_and_nothing_is_sent(run_flow):
    carrier = _link(_node("deploy", is_remote=True, remote_targets="srv1"), _logger("w", "x"))
    process, root = run_flow(
        Graph(roots=[carrier]),
        prepare=lambda main: main.with_name(f"{main.stem}.remote.deploy.sh").unlink(),
    )
    assert "Remote failed on srv1" in process.stderr
    assert list(root.rglob("*.sh")) == []


def test_ctrl_c_stops_a_remote_loop_and_the_rest_of_the_flow(fakes):
    flow_dir, env, root = fakes
    loop = _link(
        _node("calc", NodeType.LOOP, is_remote=True, remote_targets="srv1",
              type_data={"index": "i", "mode": "list", "items": "\n".join("abcdefgh")}),
        _node("w", NodeType.SCRIPT,
              type_data={"language": "", "body": LOG.format("$i") + "\nsleep 0.2"}),
    )
    main = write_timestamped_bash_script(
        Graph(roots=[loop, _logger("after", "after")]), flow_dir / "demo.flow", "20260923-120000"
    )
    process = subprocess.Popen(
        ["bash", str(main)], env=env, cwd="/", start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 10
    while not (root / "log").exists():
        assert time.monotonic() < deadline
        time.sleep(0.02)
    os.killpg(process.pid, signal.SIGINT)      # what Ctrl-C sends the foreground group
    assert process.wait(timeout=10) == 130
    time.sleep(0.6)                             # an in-flight iteration may still finish
    lines = _log(root)
    assert len(lines) < 8
    assert " after" not in lines
