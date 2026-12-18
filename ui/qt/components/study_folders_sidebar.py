"""Hierarchical Module & Folder sidebar for Study Scripts (Studienbriefe & Vorlesungsskripte)."""

from typing import Dict, List, Optional, Set
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QMenu,
    QInputDialog,
    QMessageBox,
)

from core.library_db import (
    get_study_folders,
    create_study_folder,
    rename_study_folder,
    delete_study_folder,
)


class StudyFoldersSidebar(QFrame):
    """Collapsible dark tree sidebar for organizing study scripts into Modules and nested Folders."""

    filter_changed = Signal(object)  # "all", "unassigned", or int folder_id
    folders_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(250)
        self.setStyleSheet("""
            QFrame {
                background-color: #0D131F;
                border: 1px solid #1E2A40;
                border-radius: 10px;
            }
        """)

        self._folders: List[Dict] = []
        self._folder_map: Dict[int, Dict] = {}
        self._children_map: Dict[Optional[int], List[Dict]] = {}
        self._active_filter: object = "all"

        self._setup_ui()

    def _setup_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 12, 10, 10)
        lay.setSpacing(8)

        # Header
        lbl_title = QLabel("Module & Ordner")
        lbl_title.setStyleSheet("color: #E6EDF3; font-size: 13px; font-weight: 700; border: none; background: transparent;")
        lay.addWidget(lbl_title)

        # Quick create buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        self.btn_add_module = QPushButton("+ Modul")
        self.btn_add_module.setCursor(Qt.PointingHandCursor)
        self.btn_add_module.setFixedHeight(28)
        self.btn_add_module.setToolTip("Neues Modul auf oberster Ebene anlegen")
        self.btn_add_module.setStyleSheet("""
            QPushButton {
                background-color: #16243D;
                color: #58A6FF;
                border: 1px solid #26436E;
                border-radius: 6px;
                font-size: 11px;
                font-weight: 600;
                padding: 0 8px;
            }
            QPushButton:hover {
                background-color: #1F3559;
                border-color: #58A6FF;
                color: #FFFFFF;
            }
        """)
        self.btn_add_module.clicked.connect(lambda: self._prompt_create(parent_id=None, kind="module"))
        btn_row.addWidget(self.btn_add_module)

        self.btn_add_folder = QPushButton("+ Ordner")
        self.btn_add_folder.setCursor(Qt.PointingHandCursor)
        self.btn_add_folder.setFixedHeight(28)
        self.btn_add_folder.setToolTip("Neuen Ordner (im ausgewählten Modul/Ordner oder oben) anlegen")
        self.btn_add_folder.setStyleSheet("""
            QPushButton {
                background-color: #141C2B;
                color: #C9D1D9;
                border: 1px solid #26334A;
                border-radius: 6px;
                font-size: 11px;
                font-weight: 600;
                padding: 0 8px;
            }
            QPushButton:hover {
                background-color: #1F2A3E;
                border-color: #58A6FF;
                color: #FFFFFF;
            }
        """)
        self.btn_add_folder.clicked.connect(self._on_add_folder_clicked)
        btn_row.addWidget(self.btn_add_folder)

        lay.addLayout(btn_row)

        # Tree widget
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(16)
        self.tree.setAnimated(True)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        self.tree.currentItemChanged.connect(self._on_current_item_changed)
        self.tree.setStyleSheet("""
            QTreeWidget {
                background-color: transparent;
                border: none;
                color: #C9D1D9;
                font-size: 12px;
                outline: none;
            }
            QTreeWidget::item {
                padding: 5px 6px;
                border-radius: 6px;
                margin: 1px 0;
            }
            QTreeWidget::item:hover {
                background-color: #162033;
                color: #FFFFFF;
            }
            QTreeWidget::item:selected {
                background-color: #1F6FEB;
                color: #FFFFFF;
                font-weight: 600;
            }
        """)
        lay.addWidget(self.tree, 1)

    def get_subtree_ids(self, folder_id: int) -> Set[int]:
        """Returns folder_id plus all nested descendant folder IDs."""
        result = {folder_id}
        stack = [folder_id]
        while stack:
            curr = stack.pop()
            for child in self._children_map.get(curr, []):
                cid = child["id"]
                if cid not in result:
                    result.add(cid)
                    stack.append(cid)
        return result

    def get_all_folders(self) -> List[Dict]:
        return list(self._folders)

    def get_folder_display_path(self, folder_id: int) -> str:
        """Builds readable breadcrumb path like 'Modul 3A / Kurseinheit 1'."""
        parts = []
        curr = self._folder_map.get(folder_id)
        seen = set()
        while curr and curr["id"] not in seen:
            seen.add(curr["id"])
            parts.append(curr["name"])
            pid = curr.get("parent_id")
            curr = self._folder_map.get(pid) if pid is not None else None
        return " / ".join(reversed(parts))

    def reload(self, total_scripts: int, book_folder_map: Dict[str, int], valid_book_ids: Set[str]) -> None:
        """Rebuilds the module/folder tree with live item counts."""
        self._folders = get_study_folders()
        self._folder_map = {f["id"]: f for f in self._folders}
        self._children_map = {}
        for f in self._folders:
            self._children_map.setdefault(f.get("parent_id"), []).append(f)

        # Count assigned scripts per folder (direct + recursive)
        direct_counts: Dict[int, int] = {}
        assigned_count = 0
        for bid, fid in book_folder_map.items():
            if bid in valid_book_ids and fid in self._folder_map:
                direct_counts[fid] = direct_counts.get(fid, 0) + 1
                assigned_count += 1
        unassigned_count = max(0, total_scripts - assigned_count)

        def subtree_count(fid: int) -> int:
            return sum(direct_counts.get(cid, 0) for cid in self.get_subtree_ids(fid))

        self.tree.blockSignals(True)
        self.tree.clear()

        item_all = QTreeWidgetItem([f"📚 Alle Studienbriefe ({total_scripts})"])
        item_all.setData(0, Qt.UserRole, "all")
        self.tree.addTopLevelItem(item_all)

        item_unassigned = QTreeWidgetItem([f"📥 Nicht zugeordnet ({unassigned_count})"])
        item_unassigned.setData(0, Qt.UserRole, "unassigned")
        self.tree.addTopLevelItem(item_unassigned)

        target_to_select = item_all

        def add_nodes(parent_id: Optional[int], parent_widget_item: Optional[QTreeWidgetItem]):
            nonlocal target_to_select
            for f in self._children_map.get(parent_id, []):
                fid = f["id"]
                cnt = subtree_count(fid)
                icon_prefix = "📦" if f.get("kind") == "module" and parent_id is None else "📁"
                node = QTreeWidgetItem([f"{icon_prefix} {f['name']} ({cnt})"])
                node.setData(0, Qt.UserRole, fid)
                if parent_widget_item is None:
                    self.tree.addTopLevelItem(node)
                else:
                    parent_widget_item.addChild(node)
                if self._active_filter == fid:
                    target_to_select = node
                add_nodes(fid, node)

        add_nodes(None, None)

        if self._active_filter == "unassigned":
            target_to_select = item_unassigned
        elif isinstance(self._active_filter, int) and self._active_filter not in self._folder_map:
            self._active_filter = "all"
            target_to_select = item_all

        self.tree.expandAll()
        self.tree.setCurrentItem(target_to_select)
        self.tree.blockSignals(False)

    def _on_current_item_changed(self, current: Optional[QTreeWidgetItem], _prev: Optional[QTreeWidgetItem]) -> None:
        if not current:
            return
        val = current.data(0, Qt.UserRole)
        self._active_filter = val
        self.filter_changed.emit(val)

    def _on_add_folder_clicked(self) -> None:
        curr = self.tree.currentItem()
        parent_id = None
        if curr:
            val = curr.data(0, Qt.UserRole)
            if isinstance(val, int):
                parent_id = val
        self._prompt_create(parent_id=parent_id, kind="folder")

    def _prompt_create(self, parent_id: Optional[int], kind: str) -> None:
        label = "Neues Modul anlegen" if kind == "module" and parent_id is None else "Neuen Ordner anlegen"
        prompt = "Name des Moduls (z. B. Modul 3A):" if kind == "module" and parent_id is None else "Name des Ordners (z. B. Kurseinheit 1):"
        name, ok = QInputDialog.getText(self, label, prompt)
        if ok and name.strip():
            new_id = create_study_folder(name.strip(), parent_id=parent_id, kind=kind)
            if new_id:
                self._active_filter = new_id
                self.folders_changed.emit()
                self.filter_changed.emit(new_id)

    def _on_context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if not item:
            menu = QMenu(self)
            act_mod = menu.addAction("📦 Neues Modul anlegen...")
            act_mod.triggered.connect(lambda: self._prompt_create(None, "module"))
            act_dir = menu.addAction("📁 Neuen Ordner anlegen...")
            act_dir.triggered.connect(lambda: self._prompt_create(None, "folder"))
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return

        val = item.data(0, Qt.UserRole)
        if not isinstance(val, int):
            return

        folder = self._folder_map.get(val)
        if not folder:
            return

        menu = QMenu(self)
        act_sub = menu.addAction("📁 Unterordner erstellen...")
        act_sub.triggered.connect(lambda: self._prompt_create(val, "folder"))

        act_ren = menu.addAction("✏️ Umbenennen...")
        act_ren.triggered.connect(lambda: self._prompt_rename(val, folder["name"]))

        menu.addSeparator()
        act_del = menu.addAction("🗑️ Löschen...")
        act_del.triggered.connect(lambda: self._prompt_delete(val, folder["name"]))

        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _prompt_rename(self, folder_id: int, current_name: str) -> None:
        name, ok = QInputDialog.getText(self, "Umbenennen", "Neuer Name:", text=current_name)
        if ok and name.strip():
            rename_study_folder(folder_id, name.strip())
            self.folders_changed.emit()

    def _prompt_delete(self, folder_id: int, name: str) -> None:
        reply = QMessageBox.question(
            self,
            "Modul / Ordner löschen",
            f"Möchtest du '{name}' (inkl. eventueller Unterordner) wirklich löschen?\n\n"
            "Deine Studienbriefe bleiben dabei vollständig erhalten und landen einfach wieder unter 'Nicht zugeordnet'.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            delete_study_folder(folder_id)
            if self._active_filter == folder_id:
                self._active_filter = "all"
            self.folders_changed.emit()
            self.filter_changed.emit(self._active_filter)
