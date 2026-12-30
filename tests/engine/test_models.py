import uuid
from flower.engine.models.node import (
    Variable, VariableOperation, NodeType, Node, EXECUTABLE_TYPES, can_exec,
    RemoteConflict, has_remote_ancestor, has_remote_descendant, remote_conflict,
)
from flower.engine.models.graph import Graph


def test_variable_defaults():
    v = Variable(name="FOO", value="bar")
    assert v.description == ""
    assert v.active is True
    assert v.operation == VariableOperation.ASSIGN


def test_variable_operation_enum_values():
    assert VariableOperation.ASSIGN == "assign"
    assert VariableOperation.CONCAT == "concat"
    assert VariableOperation.ADD == "add"


def test_node_type_values():
    assert NodeType.SCRIPT == "script"
    assert NodeType.LOOP == "loop"
    assert NodeType.IF == "if"
    assert NodeType.DATA == "data"
    assert NodeType.NOOP == "noop"


def test_node_defaults():
    node = Node(id="n1", name="build", type=NodeType.SCRIPT)
    assert node.is_active is True
    assert node.is_collapsed is False
    assert node.description == ""
    assert node.variables == []
    assert node.type_data == {}
    assert node.children == []
    assert node.parent is None


def test_node_parent_excluded_from_repr():
    parent = Node(id="p", name="parent", type=NodeType.NOOP)
    child = Node(id="c", name="child", type=NodeType.NOOP, parent=parent)
    assert "parent" not in repr(child)


def test_graph_defaults():
    g = Graph()
    assert g.roots == []
    assert g.variables == []
    assert g.created_at == ""
    assert g.updated_at == ""


def test_max_children_limits_if_nodes_to_two():
    from flower.engine.models.node import MAX_CHILDREN
    assert MAX_CHILDREN[NodeType.IF] == 2


def test_max_children_has_no_limit_for_other_types():
    from flower.engine.models.node import MAX_CHILDREN
    assert MAX_CHILDREN.get(NodeType.NOOP) is None
    assert MAX_CHILDREN.get(NodeType.SCRIPT) is None
    assert MAX_CHILDREN.get(NodeType.DATA) is None
    assert MAX_CHILDREN.get(NodeType.LOOP) is None


def test_node_is_not_executable_by_default():
    assert Node(id="n1", name="build", type=NodeType.SCRIPT).is_executable is False


def test_executable_types_are_script_and_data():
    assert EXECUTABLE_TYPES == frozenset({NodeType.SCRIPT, NodeType.DATA})


def test_can_exec_true_for_a_marked_script_or_data_node():
    for ntype in (NodeType.SCRIPT, NodeType.DATA):
        node = Node(id="n1", name="x", type=ntype, is_executable=True)
        assert can_exec(node) is True


def test_can_exec_false_for_a_marked_noop_if_or_loop_node():
    for ntype in (NodeType.NOOP, NodeType.IF, NodeType.LOOP):
        node = Node(id="n1", name="x", type=ntype, is_executable=True)
        assert can_exec(node) is False


def test_can_exec_false_for_any_unmarked_node():
    for ntype in NodeType:
        assert can_exec(Node(id="n1", name="x", type=ntype)) is False


def _chain(*flags: bool) -> list[Node]:
    """A single-branch tree root -> child -> ..., one node per flag, each
    node's is_remote taken from its flag."""
    nodes = [
        Node(id=str(uuid.uuid4()), name=f"n{i}", type=NodeType.NOOP, is_remote=flag)
        for i, flag in enumerate(flags)
    ]
    for parent, child in zip(nodes, nodes[1:]):
        parent.children.append(child)
        child.parent = parent
    return nodes


def test_node_remote_defaults():
    node = Node(id="x", name="n", type=NodeType.NOOP)
    assert node.is_remote is False
    assert node.remote_targets == ""


def test_remote_conflict_is_none_on_a_plain_tree():
    _, child, _ = _chain(False, False, False)
    assert remote_conflict(child) is None


def test_remote_conflict_ignores_the_node_own_flag():
    _, child, _ = _chain(False, True, False)
    assert remote_conflict(child) is None


def test_remote_conflict_reports_a_remote_ancestor():
    _, _, leaf = _chain(True, False, False)
    assert has_remote_ancestor(leaf) is True
    assert remote_conflict(leaf) == RemoteConflict.ANCESTOR


def test_remote_conflict_reports_a_remote_descendant():
    root, _, _ = _chain(False, False, True)
    assert has_remote_descendant(root) is True
    assert remote_conflict(root) == RemoteConflict.DESCENDANT


def test_an_ancestor_conflict_takes_precedence_over_a_descendant_one():
    _, child, _ = _chain(True, False, True)
    assert remote_conflict(child) == RemoteConflict.ANCESTOR


def test_a_root_has_no_remote_ancestor_and_a_leaf_no_remote_descendant():
    root, leaf = _chain(True, True)
    assert has_remote_ancestor(root) is False
    assert has_remote_descendant(leaf) is False
