from __future__ import annotations
import re
from dataclasses import dataclass, field
from pathlib import Path
from flower.engine.models.graph import Graph
from flower.engine.models.node import Node, NodeType, Variable, VariableOperation


def _shell_quote(value: str) -> str:
    """Wrap value in single quotes for safe literal interpolation in bash,
    escaping any embedded single quote as '\\''."""
    return "'" + value.replace("'", "'\\''") + "'"


def _declare_variable(var: Variable) -> str:
    """Bash declaration line for one active variable, per its operation,
    followed by an export line so the variable is visible in the
    environment of any external interpreter invoked via heredoc (see
    _script_body_lines). Any operation value other than CONCAT/ADD
    (including unrecognized legacy values) is treated as ASSIGN."""
    if var.operation == VariableOperation.CONCAT:
        assignment = f"{var.name}+={_shell_quote(var.value)}"
    elif var.operation == VariableOperation.ADD:
        assignment = f"{var.name}=$(({var.name} + {var.value}))"
    else:
        assignment = f"{var.name}={_shell_quote(var.value)}"
    return f"{assignment}\nexport {var.name}"


DEFAULT_INTERPRETERS: dict[str, str] = {
    "sh":         "sh",
    "python":     "python3",
    "powershell": "pwsh",
    "javascript": "node",
}


def _script_body_lines(node: Node, interpreters: dict[str, str], pad: str = "") -> list[str]:
    """Lines to append after a node's block for its NodeType.SCRIPT body.
    Empty list if the node isn't a script node or has no body. bash (absent
    from `interpreters`) and any unrecognized/legacy language value fall
    back to inserting the body inline, with no heredoc. `pad` is applied
    only to the heredoc's opening command line -- never to `body` or the
    closing `delimiter` line, since indenting either could corrupt
    whitespace-significant body content or break the heredoc's terminator
    recognition (which requires column 0)."""
    if node.type != NodeType.SCRIPT:
        return []
    body = node.type_data.get("body", "").rstrip("\n")
    if not body:
        return []
    command = interpreters.get(node.type_data.get("language", ""))
    if command is None:
        return [body]
    delimiter = f"FL_SCRIPT_{node.id}"
    return [f"{pad}{command} <<'{delimiter}'", body, delimiter]


def _loop_index(node: Node) -> str:
    """Loop variable name for a LOOP node, falling back to a generated one
    when the user left the field empty -- an empty name would produce
    invalid bash and break the whole script."""
    return node.type_data.get("index", "") or "FL_LOOP_INDEX"


def _loop_header(node: Node) -> str:
    """The `for ...; do` line for a LOOP node. `range` builds a C-style
    arithmetic loop with an inclusive upper bound, so start > end simply
    yields no iteration. `list` quotes each non-blank line of `items`
    literally, stripping surrounding whitespace; an empty list yields
    `for x in ; do`, which bash accepts and never iterates. `expression`
    inserts the command verbatim into an unquoted command substitution, so
    globs, `~`, pipes and variables are expanded by bash and the output is
    word-split on whitespace -- the exact opposite of `list`, which is fully
    literal; an empty expression yields `for x in $(); do`, valid bash that
    never iterates. Any other mode value (including unrecognized legacy
    values) is treated as range, matching LoopEditor.set_data()."""
    index = _loop_index(node)
    mode = node.type_data.get("mode", "range")
    if mode == "list":
        items = " ".join(
            _shell_quote(item)
            for item in (line.strip() for line in node.type_data.get("items", "").splitlines())
            if item
        )
        return f"for {index} in {items}; do"
    if mode == "expression":
        return f"for {index} in $({node.type_data.get('expression', '').strip()}); do"
    start = node.type_data.get("start", 0)
    end   = node.type_data.get("end", 0)
    step  = node.type_data.get("step", 1)
    return f"for (({index}={start}; {index}<={end}; {index}+={step})); do"


@dataclass(frozen=True)
class RemoteSettings:
    """User preferences baked into a generated script that has remote nodes:
    `ssh_options` is inserted unquoted in every ssh and scp call, `cleanup`
    deletes the script from the target once it has run."""
    ssh_options: str  = ""
    cleanup:     bool = False


@dataclass
class GeneratedScripts:
    """The main script, plus one sub-script per remote block, keyed by the
    file name the main script refers to it by."""
    main:    str
    remotes: dict[str, str] = field(default_factory=dict)


@dataclass
class _Remotes:
    """Sub-scripts collected while generating one main script. `stem` is the
    main script's own file stem, which prefixes every sub-script name."""
    stem:    str
    scripts: dict[str, str] = field(default_factory=dict)
    _names:  set[str]       = field(default_factory=set)

    def claim(self, label: str, suffixes: tuple[str, ...] = ("",)) -> str:
        """Unique file-name base (no extension) for a remote node named
        `label`, whose sub-scripts are `<base><suffix>.sh` for each suffix --
        an IF node claims ".then" and ".else" at once. Every file name is
        reserved, so no two nodes can end up with the same file, whatever
        their names (an IF "check" against a node "check.then"). A taken
        name gets -2, -3... in pre-order.

        The stem is sanitized like the label, without the length cap: a
        flow name is free text too, and the resulting name is inserted
        unquoted in the script and re-parsed by the target's shell."""
        base = f"{_LABEL_RE.sub('_', self.stem)}.remote.{_slug(label)}"
        candidate, n = base, 2
        while any(f"{candidate}{suffix}.sh" in self._names for suffix in suffixes):
            candidate = f"{base}-{n}"
            n += 1
        self._names.update(f"{candidate}{suffix}.sh" for suffix in suffixes)
        return candidate


def _remote_targets(node: Node) -> str:
    """The node's targets, one per non-blank line, stripped and joined with a
    space -- deliberately unquoted, so bash expands `deploy@$HOST` and splits
    a `$HOSTS` holding several hosts."""
    return " ".join(
        line.strip() for line in node.remote_targets.splitlines() if line.strip()
    )


def _remote_header(settings: RemoteSettings) -> list[str]:
    """Lines emitted once, after the flow banner, when the main script holds
    at least one remote block. fl_remote() sends the env resolved at call
    time (export -p) followed by the sub-script as one payload file, runs it
    on the target and returns its exit code. A sub-script that cannot be
    read (the main script copied without it) fails the call before anything
    is sent, rather than running an env-only payload that reports success.
    fl_prefix() tags each line a remote loop's queue prints with its target,
    so the parallel queues stay readable in the one run terminal; the `||`
    keeps a last line that has no newline."""
    command = "bash /tmp/$3"
    if settings.cleanup:
        command = "bash /tmp/$3; rc=\\$?; rm -f /tmp/$3; exit \\$rc"
    return [
        "",
        'FL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
        f"FL_SSH_OPTS={_shell_quote(settings.ssh_options)}",
        "",
        "fl_remote() {  # $1 target, $2 local sub-script, $3 file name on the target",
        "    local payload rc",
        "    payload=$(mktemp) || return 1",
        '    { export -p; cat "$2"; } > "$payload" || { rm -f "$payload"; return 1; }',
        '    scp $FL_SSH_OPTS "$payload" "$1:/tmp/$3" &&',
        f'        ssh $FL_SSH_OPTS "$1" "{command}"',
        "    rc=$?",
        '    rm -f "$payload"',
        "    return $rc",
        "}",
        "",
        "fl_prefix() {  # $1 prefix; each line read on stdin is written back behind it",
        "    local line",
        "    while IFS= read -r line || [[ -n $line ]]; do",
        "        printf '%s %s\\n' \"$1\" \"$line\"",
        "    done",
        "}",
    ]


def _sub_script(children: list[Node], interpreters: dict[str, str]) -> str:
    """A remote block's own script: its nodes at indent 0, each preceded by
    the usual blank separator. No banner and no global variable: all of it
    arrives through the payload's env. Generated without a _Remotes, so a
    remote flag found in there is ignored -- nesting is not supported."""
    lines = ["#!/bin/bash"]
    for child in children:
        lines.extend(_generate_node(child, interpreters))
    return "\n".join(lines) + "\n"


def _fanout_lines(name: str, targets: str, pad: str) -> list[str]:
    """Run sub-script `name` on each target in turn. A failure is reported
    and the next target still runs."""
    return [
        f"{pad}for FL_HOST in {targets}; do",
        f'{pad}    echo "Remote ${{FL_NODE_NAME}} -> $FL_HOST"',
        f'{pad}    fl_remote "$FL_HOST" "$FL_DIR/{name}" {name} \\',
        f'{pad}        || echo "Remote failed on $FL_HOST" >&2',
        f"{pad}done",
    ]


def _loop_fanout_lines(node: Node, name: str, pad: str) -> list[str]:
    """Spread a LOOP node's iterations over its targets, round robin: one
    background queue per target, each running its share in order, then wait
    for all queues. The index values are collected first by the regular
    loop header, so an expression is evaluated once, not once per queue.

    The empty-target guard is not cosmetic: with no target the queue step
    would be 0 and the inner loop would never end. `_$FL_K` in the remote
    file name keeps two queues on the same host (listed twice) apart.
    `wait` is given the queues' pids so it does not also wait for background
    jobs a script node may have started. `< /dev/null` stops the background
    ssh calls from competing for the terminal's stdin. Each iteration's
    output, stderr included, goes through fl_prefix() tagged
    `[<target>#<queue>]`: the queues print to the same terminal at once.
    The pipe stays inside the queue's subshell, so FL_PIDS still holds the
    subshells the trap must kill.

    Background jobs of a script start with SIGINT ignored, so Ctrl-C alone
    would stop the main script and leave the queues dispatching: the trap
    kills the queues and ends the script, as Ctrl-C does anywhere else. An
    iteration already running on a target finishes; no new one starts."""
    index = _loop_index(node)
    base  = name.removesuffix(".sh")
    return [
        f"{pad}FL_ITEMS=()",
        f"{pad}{_loop_header(node)}",
        f'{pad}    FL_ITEMS+=("${index}")',
        f"{pad}done",
        f"{pad}FL_HOSTS=({_remote_targets(node)})",
        f"{pad}if (( ${{#FL_HOSTS[@]}} == 0 )); then",
        f'{pad}    echo "Remote ${{FL_NODE_NAME}}: no target" >&2',
        f"{pad}else",
        f"{pad}    FL_PIDS=()",
        f"""{pad}    trap 'kill "${{FL_PIDS[@]}}" 2>/dev/null; exit 130' INT TERM""",
        f"{pad}    for ((FL_T=0; FL_T<${{#FL_HOSTS[@]}}; FL_T++)); do",
        f"{pad}        (",
        f"{pad}            for ((FL_K=FL_T; FL_K<${{#FL_ITEMS[@]}}; FL_K+=${{#FL_HOSTS[@]}})); do",
        f"{pad}                {index}=${{FL_ITEMS[FL_K]}}",
        f"{pad}                export {index}",
        f"{pad}                {{",
        f'{pad}                    echo "Remote ${{FL_NODE_NAME}} -> ${{FL_HOSTS[FL_T]}} ({index}=${index})"',
        f'{pad}                    fl_remote "${{FL_HOSTS[FL_T]}}" "$FL_DIR/{name}" "{base}_$FL_K.sh" < /dev/null \\',
        f'{pad}                        || echo "Remote failed on ${{FL_HOSTS[FL_T]}} ({index}=${index})" >&2',
        f'{pad}                }} 2>&1 | fl_prefix "[${{FL_HOSTS[FL_T]}}#$FL_T]"',
        f"{pad}            done",
        f"{pad}        ) &",
        f"{pad}        FL_PIDS+=($!)",
        f"{pad}    done",
        f'{pad}    wait "${{FL_PIDS[@]}}"',
        f"{pad}    trap - INT TERM",
        f"{pad}fi",
    ]


def _is_remote_carrier(node: Node, children: list[Node], remotes: _Remotes | None) -> bool:
    """Whether `node` switches `children` to remote execution: it is flagged,
    it is not itself inside a remote block (remotes is None there), and at
    least one of those children would generate anything."""
    return remotes is not None and node.is_remote and any(c.is_active for c in children)


def _branch_lines(
    child: Node, base: str | None, suffix: str, targets: str,
    interpreters: dict[str, str], indent: int, remotes: _Remotes | None,
) -> list[str]:
    """Lines for one IF branch: the child itself, or, when the IF node is a
    remote carrier (`base` set), a fan-out to a sub-script holding it. An
    inactive child generates nothing either way."""
    if base is not None and child.is_active:
        name = f"{base}.{suffix}.sh"
        remotes.scripts[name] = _sub_script([child], interpreters)
        return _fanout_lines(name, targets, "    " * indent)
    return _generate_node(child, interpreters, indent, leading_blank=False, remotes=remotes)


def _generate_node(
    node: Node, interpreters: dict[str, str], indent: int = 0, leading_blank: bool = True,
    remotes: _Remotes | None = None,
) -> list[str]:
    """Lines for `node` and its subtree. Empty list if `node.is_active` is
    False (its whole subtree is skipped, matching traverse()'s former
    semantics). `indent` is the nesting depth in 4-space units, incremented
    only when descending into an IF node's then/else block or a LOOP node's
    body -- plain parent/child sequencing (non-IF, non-LOOP) stays at the
    same depth, matching the flat, unindented output this replaces.
    `leading_blank` adds the blank
    separator line used between flat sibling blocks; it is False for the
    first node of a then/else branch, since the if/else line itself already
    marks the start of that block. Only ever reads children[0]/children[1]
    for an IF node -- any child beyond index 1 is silently ignored (the UI
    prevents an IF node from having more than 2 children in the first
    place; see MAX_CHILDREN in models/node.py).

    A LOOP node wraps its whole child list in a `for` loop and exports the
    index on every iteration, so a child script node's external interpreter
    (invoked via heredoc, in its own process) can read it. The node's own
    variables stay outside the loop and are therefore evaluated once. No `:`
    filler is needed for an empty body: the `export` line already keeps
    `do ... done` non-empty.

    `remotes` collects the sub-scripts of remote blocks; it is None inside a
    sub-script, which is what makes a nested remote flag inert. A remote
    node keeps its own block local and replaces its children by a fan-out
    to a sub-script holding them."""
    if not node.is_active:
        return []
    pad = "    " * indent
    lines = [""] if leading_blank else []
    lines.append(f"{pad}FL_NODE_NAME={_shell_quote(node.name)}")
    lines.append(f"{pad}echo Executing ${{FL_NODE_NAME}}")
    for v in node.variables:
        if v.active:
            lines.append("\n".join(pad + line for line in _declare_variable(v).split("\n")))

    if node.type == NodeType.IF:
        condition = node.type_data.get("condition", "")
        lines.append(f"{pad}if [ {condition} ]; then")
        # Claimed once for both branches, so they share one base name.
        base = (
            remotes.claim(node.name, (".then", ".else"))
            if _is_remote_carrier(node, node.children[:2], remotes) else None
        )
        targets = _remote_targets(node)
        true_lines = (
            _branch_lines(node.children[0], base, "then", targets, interpreters, indent + 1, remotes)
            if node.children else []
        )
        lines.extend(true_lines if true_lines else [f"{pad}    :"])
        false_lines = (
            _branch_lines(node.children[1], base, "else", targets, interpreters, indent + 1, remotes)
            if len(node.children) > 1 else []
        )
        if false_lines:
            lines.append(f"{pad}else")
            lines.extend(false_lines)
        lines.append(f"{pad}fi")
    elif node.type == NodeType.LOOP and _is_remote_carrier(node, node.children, remotes):
        name = f"{remotes.claim(node.name)}.sh"
        remotes.scripts[name] = _sub_script(node.children, interpreters)
        lines.extend(_loop_fanout_lines(node, name, pad))
    elif node.type == NodeType.LOOP:
        lines.append(f"{pad}{_loop_header(node)}")
        lines.append(f"{pad}    export {_loop_index(node)}")
        for i, child in enumerate(node.children):
            lines.extend(_generate_node(child, interpreters, indent + 1, leading_blank=i > 0,
                                        remotes=remotes))
        lines.append(f"{pad}done")
    else:
        lines.extend(_script_body_lines(node, interpreters, pad))
        if _is_remote_carrier(node, node.children, remotes):
            name = f"{remotes.claim(node.name)}.sh"
            remotes.scripts[name] = _sub_script(node.children, interpreters)
            lines.extend(_fanout_lines(name, _remote_targets(node), pad))
        else:
            for child in node.children:
                lines.extend(_generate_node(child, interpreters, indent, remotes=remotes))
    return lines


def generate_scripts(
    graph: Graph, flow_name: str, interpreters: dict[str, str] | None = None,
    remote: RemoteSettings | None = None, script_stem: str | None = None,
) -> GeneratedScripts:
    """Build the main script for `graph` and one sub-script per remote block.
    `flow_name` is the display name of the .flow file (e.g. "demo.flow"),
    echoed once before any node. `interpreters` maps a script node's language
    (sh/python/powershell/javascript) to the shell command invoked via
    heredoc; defaults to DEFAULT_INTERPRETERS when None. `remote` defaults to
    RemoteSettings(). `script_stem` is the stem of the file the main script
    will be written to, since the main script refers to its sub-scripts by
    name; defaults to the stem of `flow_name`. Pure function -- no filesystem
    access. A graph without an effective remote node yields exactly the
    script it always did, and no sub-script."""
    interpreters = interpreters if interpreters is not None else DEFAULT_INTERPRETERS
    remotes = _Remotes(script_stem if script_stem is not None else Path(flow_name).stem)
    lines = []

    active_global_vars = [v for v in graph.variables if v.active]
    if active_global_vars:
        lines.append("")
        for v in active_global_vars:
            lines.append(_declare_variable(v))

    for root in graph.roots:
        lines.extend(_generate_node(root, interpreters, remotes=remotes))

    # The header depends on whether any remote block was met, so it is built
    # once the nodes are.
    header = ["#!/bin/bash", "", f"echo Executing flow {_shell_quote(flow_name)}"]
    if remotes.scripts:
        header.extend(_remote_header(remote if remote is not None else RemoteSettings()))
    return GeneratedScripts("\n".join(header + lines) + "\n", remotes.scripts)


def generate_bash_script(
    graph: Graph, flow_name: str, interpreters: dict[str, str] | None = None,
    remote: RemoteSettings | None = None,
) -> str:
    """The main script alone -- see generate_scripts()."""
    return generate_scripts(graph, flow_name, interpreters, remote).main


def _write_script(text: str, script_path: Path) -> None:
    script_path.write_text(text, encoding="utf-8")
    script_path.chmod(0o755)


def _write_scripts(
    graph: Graph, flow_path: Path, script_path: Path,
    interpreters: dict[str, str] | None, remote: RemoteSettings | None,
) -> None:
    """Write the main script to `script_path` and each sub-script next to
    it, all executable."""
    scripts = generate_scripts(graph, flow_path.name, interpreters, remote, script_path.stem)
    _write_script(scripts.main, script_path)
    for name, text in scripts.remotes.items():
        _write_script(text, script_path.with_name(name))


def write_bash_script(
    graph: Graph, flow_path: Path, interpreters: dict[str, str] | None = None,
    remote: RemoteSettings | None = None,
) -> None:
    """Generate the script for `graph` and write it next to `flow_path`
    (same file name, .sh extension), then make it executable. Sub-scripts
    of remote blocks are written alongside."""
    _write_scripts(graph, flow_path, flow_path.with_suffix(".sh"), interpreters, remote)

_LABEL_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(label: str) -> str:
    """Filename-safe form of a node name, capped so a long name cannot blow up
    the path length. A node name is free text: separators, spaces and accented
    characters all collapse to "_". Falls back to "node" when nothing
    survives."""
    return _LABEL_RE.sub("_", label).strip("_")[:40].strip("_") or "node"


def write_timestamped_bash_script(
    graph: Graph, flow_path: Path, timestamp: str,
    interpreters: dict[str, str] | None = None, label: str = "",
    remote: RemoteSettings | None = None,
) -> Path:
    """Same content as write_bash_script, written to
    <stem>[_<label>]_<timestamp>.sh next to flow_path. Returns the path
    written, so the caller knows what to execute. `timestamp` is injected by
    the caller (not computed here) to keep this function deterministic and
    testable. `label` names a partial run after its target node; it is
    sanitized here rather than by the caller, since a node name is free
    text."""
    suffix = f"_{_slug(label)}" if label else ""
    script_path = flow_path.with_name(f"{flow_path.stem}{suffix}_{timestamp}.sh")
    _write_scripts(graph, flow_path, script_path, interpreters, remote)
    return script_path
