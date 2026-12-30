from __future__ import annotations
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QStackedWidget, QSplitter, QApplication, QMessageBox,
)
from qt_parameters import BoolParameter, ComboParameter, ParameterEditor, ParameterForm
from PySide6.QtCore import Qt, Signal
from flower.engine.models.node import (
    Node, NodeType, MAX_CHILDREN, EXECUTABLE_TYPES, RemoteConflict, remote_conflict,
)
from flower.app.editor.type_editors import make_type_editor
from flower.app.editor.params import LiveStringParameter, setup_form, stretch_last_row
from flower.app.vars_panel import VarsPanel
from flower.app.notes_panel import NotesPanel, bind_notes_to_splitter
from flower.app.prefs.theme import is_dark
from flower.i18n import t

# (background, text) pairs, keyed by whether the app is currently dark.
_DESCRIPTION_COLORS = {
    True:  ("#898989", "#F0F0F0"),   # gris souris
    False: ("#D8D8D8", "#2B2B2B"),   # gris souris clair
}
_VARIABLES_COLORS = {
    True:  ("#2E5F66", "#F0F0F0"),   # bleu pétrole
    False: ("#CFE6E9", "#1B3A40"),   # bleu pétrole clair
}


class NodeForm(QWidget):
    """Formulaire d'édition complet pour un nœud.

    Trois sections dans un splitter vertical :
    description, variables (toutes deux indépendantes du type de nœud),
    puis le corps du nœud (type, nom, actif et l'éditeur spécifique au type).
    """

    exec_state_changed = Signal(bool)

    def __init__(self, node: Node, parent=None):
        super().__init__(parent)
        self._node = node

        # ── Section 1 : description ──────────────────────────────────────────
        self._description = NotesPanel(title=t("panel.description.title"))
        self._description.set_text(node.description)

        # ── Section 2 : variables ────────────────────────────────────────────
        self._vars = VarsPanel(title=t("panel.vars.title"))
        self._vars.set_variables(node.variables)

        self._apply_theme_colors()
        app = QApplication.instance()
        if app is not None:
            app.paletteChanged.connect(self._apply_theme_colors)

        # ── Section 3 : corps du nœud ────────────────────────────────────────
        self._type_combo = ComboParameter("type")
        self._type_combo.set_label(t("form.type"))
        self._type_combo.set_items([(nt.value, nt) for nt in NodeType])
        self._type_combo.set_value(node.type)

        self._name = LiveStringParameter("name")
        self._name.set_label(t("form.name"))
        self._name.set_value(node.name)
        self._active = BoolParameter("active")
        self._active.set_label(t("form.active"))
        self._active.set_value(node.is_active)
        self._executable = BoolParameter("executable")
        self._executable.set_label(t("form.executable"))
        self._executable.set_value(node.is_executable)
        self._remote = BoolParameter("remote")
        self._remote.set_label(t("form.remote"))
        self._remote.set_value(node.is_remote)
        self._targets = LiveStringParameter("targets")
        self._targets.set_label(t("form.remote_targets"))
        self._targets.set_area(True)
        self._targets.set_placeholder(t("form.remote_targets.placeholder"))
        self._targets.set_value(node.remote_targets)

        self._stack: QStackedWidget = QStackedWidget()
        self._type_editors: dict[NodeType, QWidget] = {}
        for nt in NodeType:
            editor = make_type_editor(nt)
            self._type_editors[nt] = editor
            self._stack.addWidget(editor)

        self._body = setup_form(ParameterEditor(), nested=False)
        for param in (
            self._type_combo, self._name, self._active, self._executable,
            self._remote, self._targets,
        ):
            self._body.add_parameter(param)
        self._body.add_widget(self._stack)
        stretch_last_row(self._body)

        # Connected only once the initial values are in: set_items() and
        # set_value() emit too.
        self._refresh_type_editor(node.type)
        self._refresh_executable_row(node.type)
        self._refresh_remote_rows()
        self._type_combo.value_changed.connect(self._on_type_changed)
        self._remote.value_changed.connect(self._refresh_remote_rows)
        self._executable.value_changed.connect(self._emit_exec_state)
        self._active.value_changed.connect(self._emit_exec_state)

        # ── Assemblage ───────────────────────────────────────────────────────
        self._splitter = QSplitter(Qt.Orientation.Vertical)
        self._splitter.addWidget(self._description)
        self._splitter.addWidget(self._vars)
        self._splitter.addWidget(self._body)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 0)
        self._splitter.setStretchFactor(2, 1)
        self._splitter.setSizes([100, 180, 320])
        bind_notes_to_splitter(self._description, self._splitter, index=0)
        bind_notes_to_splitter(self._vars, self._splitter, index=1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._splitter)

    def _apply_theme_colors(self, *_args) -> None:
        dark = is_dark(QApplication.instance())
        bg, text = _DESCRIPTION_COLORS[dark]
        self._description.set_theme(bg, text)
        bg, text = _VARIABLES_COLORS[dark]
        self._vars.set_theme(bg, text)

    def set_name_visible(self, visible: bool) -> None:
        """Hide the name row when the form is docked (the dock header already
        shows an editable name)."""
        # qt-parameters mirrors the row's visibility onto its label.
        self._name.setVisible(visible)

    def set_name(self, name: str) -> None:
        self._name.set_value(name)

    def _on_type_changed(self, _value) -> None:
        ntype = NodeType(self._type_combo.value())
        max_children = MAX_CHILDREN.get(ntype)
        if max_children is not None and len(self._node.children) > max_children:
            QMessageBox.warning(
                self, t("dialog.type_incompatible.title"),
                t("dialog.type_incompatible.body",
                  type=ntype.value, max=max_children,
                  count=len(self._node.children)),
            )
            # Blocked on the parameter, not its inner combo: set_value()
            # emits value_changed, which would re-enter this handler.
            blocked = self._type_combo.blockSignals(True)
            self._type_combo.set_value(self._node.type)
            self._type_combo.blockSignals(blocked)
            # The combo is back on the node's own type, so the executable row
            # has to follow it: otherwise it stays disabled from the type that
            # was just refused, with an eligible type showing in the combo.
            self._refresh_executable_row(self._node.type)
            self._emit_exec_state()
            # Restore the visible editor without going through
            # _refresh_type_editor(), which would call set_data() and
            # overwrite the user's unapplied edits with the node's own data.
            self._stack.setCurrentWidget(self._type_editors[self._node.type])
            return
        self._refresh_type_editor(ntype)
        self._refresh_executable_row(ntype)
        self._emit_exec_state()

    def _refresh_type_editor(self, ntype: NodeType) -> None:
        editor = self._type_editors[ntype]
        if ntype == self._node.type:
            editor.set_data(self._node.type_data)
        self._stack.setCurrentWidget(editor)

    def exec_state(self) -> bool:
        """Whether the Exec affordance should be live for the values currently
        in the form -- not for those in the node, which only receives them on
        apply."""
        return (
            self._executable.value()
            and NodeType(self._type_combo.value()) in EXECUTABLE_TYPES
            and self._active.value()
        )

    def _emit_exec_state(self, *_args) -> None:
        self.exec_state_changed.emit(self.exec_state())

    def _refresh_executable_row(self, ntype: NodeType) -> None:
        """Only script and data nodes can be run up to, so for any other type
        the row is disabled and the flag does not apply -- but it is left
        checked so a round trip through an ineligible type (e.g. script ->
        noop -> script, all before Apply) does not silently drop the
        user's pending choice. get_node_data() and exec_state() already gate
        on the type, so persistence is unaffected."""
        # qt-parameters mirrors the enabled state onto the row's label.
        self._executable.setEnabled(ntype in EXECUTABLE_TYPES)

    def _refresh_remote_rows(self, *_args) -> None:
        """The flag is refused when it would nest one remote block in another.
        A flag the node already has is left checked, so a hand-edited nested
        flag stays visible, though inert. The targets row only shows while
        the flag is checked; its text is kept either way, so unchecking by
        mistake loses nothing."""
        conflict = remote_conflict(self._node)
        # qt-parameters mirrors the enabled state onto the row's label.
        self._remote.setEnabled(conflict is None)
        # Qt's own tooltip, on the row and its label: qt-parameters never
        # shows its tooltip on a disabled label, and the tip only matters
        # while the row is disabled.
        # Built here, not at import time: the catalog is not loaded yet then.
        # Literal t() calls, so the catalog tests see the keys.
        tips = {
            RemoteConflict.ANCESTOR:   t("form.remote.conflict.ancestor"),
            RemoteConflict.DESCENDANT: t("form.remote.conflict.descendant"),
        }
        tip = tips[conflict] if conflict is not None else ""
        self._remote.setToolTip(tip)
        ParameterForm.label(self._remote).setToolTip(tip)
        # Set on the label explicitly: qt-parameters mirrors visibility through
        # Show/Hide events, which a form not yet on screen never receives.
        visible = self._remote.value()
        self._targets.setVisible(visible)
        ParameterForm.label(self._targets).setVisible(visible)

    def get_node_data(self) -> dict:
        ntype = NodeType(self._type_combo.value())
        return {
            "name":          self._name.value(),
            "type":          ntype,
            "is_active":     self._active.value(),
            "is_executable": self._executable.value() and ntype in EXECUTABLE_TYPES,
            "is_remote":      self._remote.value(),
            "remote_targets": self._targets.value(),
            "description":   self._description.text(),
            "type_data":     self._type_editors[ntype].get_data(),
            "variables":     self._vars.get_variables(),
        }

    def apply_to_node(self) -> Node:
        data = self.get_node_data()
        self._node.name          = data["name"]
        self._node.type          = data["type"]
        self._node.is_active     = data["is_active"]
        self._node.is_executable = data["is_executable"]
        # Re-checked at apply time, not only when the form was built: another
        # editor may have flagged a relative since. A flag the node already
        # had is kept, so applying never silently rewrites a hand-edited flow.
        self._node.is_remote = data["is_remote"] and (
            self._node.is_remote or remote_conflict(self._node) is None
        )
        self._node.remote_targets = data["remote_targets"]
        self._node.description   = data["description"]
        self._node.type_data     = data["type_data"]
        self._node.variables     = data["variables"]
        return self._node
