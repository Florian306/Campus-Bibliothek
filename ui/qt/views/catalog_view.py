"""Catalog and Library View for PySide6.
Provides dual view modes: Interactive Shelf Grid & Searchable Table List.
Supports Ctrl/Shift multi-selection and 1-click sibling chapter group merging.
"""

import os
import subprocess
from typing import Any, Dict, List, Optional, Set
from PySide6.QtCore import Qt, Signal, QTimer, QEvent
from PySide6.QtGui import QFont, QColor, QAction
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QScrollArea,
    QGridLayout,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QMenu,
    QApplication,
    QMessageBox,
    QCheckBox,
    QComboBox,
    QFrame,
    QSizePolicy,
)

from ui.qt.components.book_card import BookCard
from ui.qt.components.category_chips import CategoryChipsBar
from ui.qt.components.fulltext_search_overlay import FullTextSearchOverlay
from ui.qt.components.study_folders_sidebar import StudyFoldersSidebar
from ui.qt.icons import create_vector_icon, create_vector_pixmap
from ui.qt.theme import NoFocusItemDelegate
from core.library_db import (
    get_all_books,
    get_book_by_id,
    get_category_counts,
    toggle_desk_item,
    update_reading_progress,
    open_pdf_in_edge,
    get_book_categories,
    delete_book,
    set_book_doc_type,
    resolve_and_heal_book_path,
    assign_book_to_study_folder,
    get_study_folder_book_map,
    create_study_folder,
)
from core.config import load_config
from ui.qt.dialogs.pdf_reader_dialog import PdfReaderDialog


class CatalogView(QWidget):
    """Main Catalog and Library browser."""

    book_launched = Signal(str)       # book_id
    quick_look_requested = Signal(str) # book_id
    desk_toggled = Signal(str)        # book_id
    data_changed = Signal()
    open_inbox_requested = Signal()

    def __init__(self, mode: str = "books", parent=None):
        super().__init__(parent)
        self.mode = mode  # "books" or "study_scripts"
        self.view_mode = "shelf"
        self.doc_type_filter = "study_script" if mode == "study_scripts" else "book"
        self._empty_state_widget: Optional[QFrame] = None
        self.setAcceptDrops(True)
        self.master_books: List[Dict[str, Any]] = []
        self.filtered_books: List[Dict[str, Any]] = []
        self.selected_book_id: Optional[str] = None
        self.selected_book_ids: Set[str] = set()
        self.current_category = "Alle"
        self.search_term = ""
        self.sort_mode = "title_asc"
        self.active_letter: str = "Alle"
        self._letter_buttons: Dict[str, QPushButton] = {}
        self.active_study_folder: object = "all"
        self._study_folder_map: Dict[str, int] = {}
        self.study_sidebar: Optional[StudyFoldersSidebar] = None

        # Shelf cards cache
        self.cards_dict: Dict[str, BookCard] = {}
        self._shelf_render_idx = 0
        self._current_cols = 0
        self._shelf_batch_timer = QTimer(self)
        self._shelf_batch_timer.setInterval(15)
        self._shelf_batch_timer.timeout.connect(self._render_next_shelf_batch)

        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(120)
        self._resize_timer.timeout.connect(self._handle_debounced_resize)

        # Debounce timer for fulltext search input to prevent query hammering
        self._fts_debounce_timer = QTimer(self)
        self._fts_debounce_timer.setSingleShot(True)
        self._fts_debounce_timer.setInterval(220)
        self._fts_debounce_timer.timeout.connect(self._trigger_debounced_fts)

        self._build_ui()

    def _build_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(24, 22, 24, 20)
        main_layout.setSpacing(14)

        # -------------------------------------------------------------
        # 1. Top Header Bar
        # -------------------------------------------------------------
        top_bar = QHBoxLayout()

        title_box = QVBoxLayout()
        title_box.setSpacing(2)

        title_row = QHBoxLayout()
        title_text = "Studienbriefe & Vorlesungsskripte" if self.mode == "study_scripts" else "Katalog & Literaturverzeichnis"
        lbl_title = QLabel(title_text)
        lbl_title.setFont(QFont("Segoe UI", 16, QFont.Bold))
        lbl_title.setStyleSheet("color: #F0F6FC;")
        title_row.addWidget(lbl_title)

        init_badge = "0 Studienbriefe" if self.mode == "study_scripts" else "0 Bücher"
        self.lbl_badge_total = QLabel(init_badge)
        self.lbl_badge_total.setFont(QFont("Segoe UI", 9, QFont.Bold))
        self.lbl_badge_total.setStyleSheet("""
            QLabel {
                background-color: #162035;
                color: #58A6FF;
                border: 1px solid #233454;
                border-radius: 10px;
                padding: 3px 12px;
            }
        """)
        title_row.addWidget(self.lbl_badge_total)
        title_row.addStretch()
        title_box.addLayout(title_row)

        desc_text = (
            "Zentrales Register aller archivierten Kurseinheiten, Module und Skripte"
            if self.mode == "study_scripts"
            else "Zentrales Register aller archivierten Fach- und Lehrbücher mit Volltext-Index"
        )
        lbl_desc = QLabel(desc_text)
        lbl_desc.setFont(QFont("Segoe UI", 9))
        lbl_desc.setStyleSheet("color: #8B949E;")
        title_box.addWidget(lbl_desc)

        top_bar.addLayout(title_box)
        top_bar.addStretch()

        # View Mode Switcher
        switch_frame = QWidget()
        switch_frame.setStyleSheet("""
            QWidget {
                background-color: #121826;
                border: 1px solid #232F48;
                border-radius: 8px;
            }
        """)
        switch_layout = QHBoxLayout(switch_frame)
        switch_layout.setContentsMargins(3, 3, 3, 3)
        switch_layout.setSpacing(4)

        self.btn_shelf = QPushButton("  Bücherregal")
        self.btn_shelf.setIcon(create_vector_icon("library", "#FFFFFF", 16))
        self.btn_shelf.setCursor(Qt.PointingHandCursor)
        self.btn_shelf.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1F6FEB, stop:1 #388BFD); color: #FFFFFF; font-weight: bold; border: none; border-radius: 5px; padding: 6px 14px;")
        self.btn_shelf.clicked.connect(lambda: self._set_view_mode("shelf"))
        switch_layout.addWidget(self.btn_shelf)

        self.btn_table = QPushButton("  Tabelle")
        self.btn_table.setIcon(create_vector_icon("notes", "#8B949E", 16))
        self.btn_table.setCursor(Qt.PointingHandCursor)
        self.btn_table.setStyleSheet("background-color: transparent; color: #8B949E; border: none; border-radius: 5px; padding: 6px 14px;")
        self.btn_table.clicked.connect(lambda: self._set_view_mode("table"))
        switch_layout.addWidget(self.btn_table)

        top_bar.addWidget(switch_frame)

        # Sort Mode Selector
        self.combo_sort = QComboBox()
        self.combo_sort.setFixedHeight(34)
        self.combo_sort.setFixedWidth(185)
        self.combo_sort.setCursor(Qt.PointingHandCursor)
        self.combo_sort.setToolTip("Sortierreihenfolge für Bücherregal & Tabelle")
        self.combo_sort.addItem("↕  Titel (A – Z)", "title_asc")
        self.combo_sort.addItem("↕  Titel (Z – A)", "title_desc")
        self.combo_sort.addItem("↕  Zuletzt hinzugefügt", "recent")
        self.combo_sort.addItem("↕  Erscheinungsjahr (Neu)", "year_desc")
        self.combo_sort.addItem("↕  Seitenzahl (Umfang)", "pages_desc")
        self.combo_sort.addItem("↕  Autor (A – Z)", "author_asc")
        self.combo_sort.setStyleSheet("""
            QComboBox {
                background-color: #121826;
                color: #C9D1D9;
                border: 1px solid #232F48;
                border-radius: 8px;
                padding: 0 12px;
                font-size: 12px;
                font-weight: 600;
            }
            QComboBox:hover {
                border-color: #58A6FF;
                color: #FFFFFF;
            }
            QComboBox::drop-down {
                border: none;
                width: 22px;
            }
            QComboBox QAbstractItemView {
                background-color: #141C2E;
                color: #F0F6FC;
                selection-background-color: #1F6FEB;
                selection-color: #FFFFFF;
                border: 1px solid #324468;
                border-radius: 6px;
                padding: 4px;
                outline: none;
            }
        """)
        self.combo_sort.currentIndexChanged.connect(self._on_sort_changed)
        top_bar.addWidget(self.combo_sort)

        # Integrated All-in-One Search Capsule (Spotlight Style)
        self.search_mode = "meta"  # "meta" or "fulltext"

        self.search_capsule = QFrame()
        self.search_capsule.setStyleSheet("""
            QFrame {
                background-color: #101624;
                border: 1px solid #23314A;
                border-radius: 18px;
            }
            QFrame:hover {
                border-color: #388BFD;
            }
        """)
        capsule_lay = QHBoxLayout(self.search_capsule)
        capsule_lay.setContentsMargins(4, 3, 10, 3)
        capsule_lay.setSpacing(6)

        # Mode Pills Container
        switch_frame = QWidget()
        switch_frame.setStyleSheet("background-color: #0A0E17; border-radius: 14px; border: 1px solid #1B263B;")
        sw_lay = QHBoxLayout(switch_frame)
        sw_lay.setContentsMargins(2, 2, 2, 2)
        sw_lay.setSpacing(2)

        self.btn_mode_title = QPushButton("Titel")
        self.btn_mode_title.setCursor(Qt.PointingHandCursor)
        self.btn_mode_title.setFixedHeight(24)
        self.btn_mode_title.setStyleSheet("""
            background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1F6FEB, stop:1 #388BFD);
            color: #FFFFFF;
            font-weight: bold;
            border: none;
            border-radius: 12px;
            padding: 0 10px;
            font-size: 11px;
        """)
        self.btn_mode_title.clicked.connect(lambda: self._set_search_mode("meta"))
        sw_lay.addWidget(self.btn_mode_title)

        self.btn_mode_fts = QPushButton("🔍 Volltext")
        self.btn_mode_fts.setCursor(Qt.PointingHandCursor)
        self.btn_mode_fts.setFixedHeight(24)
        self.btn_mode_fts.setStyleSheet("""
            background-color: transparent;
            color: #8B949E;
            border: none;
            border-radius: 12px;
            padding: 0 10px;
            font-size: 11px;
            font-weight: 600;
        """)
        self.btn_mode_fts.clicked.connect(lambda: self._set_search_mode("fulltext"))
        sw_lay.addWidget(self.btn_mode_fts)
        capsule_lay.addWidget(switch_frame)

        self.ent_search = QLineEdit()
        self.ent_search.setPlaceholderText("Suchen nach Titel, Autor, Fach... (Strg+F / Tab)")
        self.ent_search.setFixedWidth(280)
        self.ent_search.setFixedHeight(28)
        self.ent_search.setStyleSheet("""
            QLineEdit {
                background: transparent;
                border: none;
                color: #FFFFFF;
                font-size: 12px;
                padding-left: 4px;
            }
        """)
        self.ent_search.textChanged.connect(self._on_search_changed)
        self.ent_search.setClearButtonEnabled(True)
        capsule_lay.addWidget(self.ent_search)

        # Hit count pill badge inside search bar
        self.lbl_search_hits = QLabel("")
        self.lbl_search_hits.setFont(QFont("Segoe UI", 9, QFont.Bold))
        self.lbl_search_hits.setStyleSheet("""
            background-color: #16243C;
            color: #58A6FF;
            border: 1px solid #263B60;
            border-radius: 9px;
            padding: 2px 8px;
            font-size: 10px;
        """)
        self.lbl_search_hits.hide()
        capsule_lay.addWidget(self.lbl_search_hits)

        top_bar.addWidget(self.search_capsule)

        main_layout.addLayout(top_bar)

        # -------------------------------------------------------------
        # 2. Category Chips Bar & A-Z Quick Jump Bar
        # -------------------------------------------------------------
        self.chips_bar = CategoryChipsBar(self)
        self.chips_bar.category_selected.connect(self._on_category_selected)
        main_layout.addWidget(self.chips_bar)

        # Compact Alphabetical Quick-Filter Strip (Alle | A B C ... Z)
        az_frame = QFrame(self)
        az_frame.setFixedHeight(34)
        az_frame.setStyleSheet("""
            QFrame {
                background-color: #0E1422;
                border: 1px solid #1E293B;
                border-radius: 8px;
            }
        """)
        az_layout = QHBoxLayout(az_frame)
        az_layout.setContentsMargins(6, 4, 6, 4)
        az_layout.setSpacing(3)

        letters = ["Alle"] + [chr(c) for c in range(ord("A"), ord("Z") + 1)]
        for ltr in letters:
            btn_l = QPushButton(ltr)
            btn_l.setCursor(Qt.PointingHandCursor)
            btn_l.setFixedHeight(24)
            if ltr == "Alle":
                btn_l.setMinimumWidth(50)
                btn_l.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
            else:
                btn_l.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            btn_l.clicked.connect(lambda checked=False, l=ltr: self._on_letter_selected(l))
            az_layout.addWidget(btn_l)
            self._letter_buttons[ltr] = btn_l

        self._update_letter_bar_styles()
        main_layout.addWidget(az_frame)

        # -------------------------------------------------------------
        # 3. Stacked View Container (Shelf vs. Table)
        # -------------------------------------------------------------
        self.stacked_views = QStackedWidget(self)

        # View 0: Virtual Shelf ScrollArea
        self.shelf_scroll = QScrollArea(self.stacked_views)
        self.shelf_scroll.setWidgetResizable(True)
        # Keep vertical scrollbar always on to guarantee 100% stable viewport width
        self.shelf_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.shelf_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.shelf_scroll.setStyleSheet("QScrollArea { border: none; background-color: transparent; }")

        self.shelf_container = QWidget(self.shelf_scroll)
        self.shelf_container.setStyleSheet("background-color: transparent;")
        self.shelf_grid = QGridLayout(self.shelf_container)
        self.shelf_grid.setContentsMargins(4, 8, 4, 16)
        self.shelf_grid.setSpacing(16)
        self.shelf_grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.shelf_scroll.setWidget(self.shelf_container)

        self.stacked_views.addWidget(self.shelf_scroll)

        # View 1: Catalog Table
        self.table_books = QTableWidget(self.stacked_views)
        self.table_books.setItemDelegate(NoFocusItemDelegate(self.table_books))
        self.table_books.setColumnCount(7)
        self.table_books.setHorizontalHeaderLabels(["Pult", "Buchtitel", "Autor", "Auflage", "Seiten", "Kapitel", "Fachbereiche"])
        self.table_books.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table_books.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table_books.horizontalHeader().setSectionResizeMode(5, QHeaderView.Fixed)
        self.table_books.setColumnWidth(5, 75)
        self.table_books.setSelectionBehavior(QTableWidget.SelectRows)
        self.table_books.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table_books.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table_books.verticalHeader().setVisible(False)
        self.table_books.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.table_books.cellDoubleClicked.connect(self._on_table_double_click)
        self.table_books.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table_books.customContextMenuRequested.connect(self._on_table_context_menu)
        self.stacked_views.addWidget(self.table_books)

        # View 2: Full-Text Search Results Overlay
        self.fts_overlay = FullTextSearchOverlay(self.stacked_views)
        self.fts_overlay.open_reader_requested.connect(self._on_fts_open_requested)
        self.stacked_views.addWidget(self.fts_overlay)

        if self.mode == "study_scripts":
            body_row = QHBoxLayout()
            body_row.setContentsMargins(0, 0, 0, 0)
            body_row.setSpacing(12)
            self.study_sidebar = StudyFoldersSidebar(self)
            self.study_sidebar.filter_changed.connect(self._on_study_folder_selected)
            self.study_sidebar.folders_changed.connect(self.load_data)
            body_row.addWidget(self.study_sidebar)
            body_row.addWidget(self.stacked_views, 1)
            main_layout.addLayout(body_row, 1)
        else:
            main_layout.addWidget(self.stacked_views)

        # -------------------------------------------------------------
        # 4. Action / Status Footer
        # -------------------------------------------------------------
        footer = QHBoxLayout()
        self.lbl_table_count = QLabel("Lade Daten...")
        self.lbl_table_count.setFixedWidth(160)
        self.lbl_table_count.setAlignment(Qt.AlignCenter)
        self.lbl_table_count.setStyleSheet("""
            QLabel {
                background-color: #1F2937;
                color: #58A6FF;
                border: 1px solid #30363D;
                border-radius: 6px;
                padding: 4px 10px;
                font-weight: bold;
            }
        """)
        footer.addWidget(self.lbl_table_count)

        lbl_tips_icon = QLabel()
        lbl_tips_icon.setPixmap(create_vector_pixmap("bulb", "#8B949E", 14))
        lbl_tips_icon.setStyleSheet("border: none; background: transparent;")
        footer.addWidget(lbl_tips_icon)

        lbl_tips = QLabel("Tipp: Strg/Shift-Klick für Mehrfachauswahl • Rechtsklick zum Kapitel-Zusammenführen")
        lbl_tips.setStyleSheet("color: #8B949E; font-size: 11px;")
        footer.addWidget(lbl_tips)
        footer.addStretch()

        btn_open = QPushButton("  PDF öffnen")
        btn_open.setIcon(create_vector_icon("desk", "#FFFFFF", 16))
        btn_open.setObjectName("primaryButton")
        btn_open.setCursor(Qt.PointingHandCursor)
        btn_open.setFixedHeight(34)
        btn_open.clicked.connect(self._open_selected_book)
        footer.addWidget(btn_open)

        btn_quick = QPushButton("  Quick-Look")
        btn_quick.setIcon(create_vector_icon("search", "#58A6FF", 16))
        btn_quick.setCursor(Qt.PointingHandCursor)
        btn_quick.setFixedHeight(34)
        btn_quick.clicked.connect(self._open_quick_look_dialog)
        footer.addWidget(btn_quick)

        self.btn_desk = QPushButton("  Auf Schreibtisch")
        self.btn_desk.setIcon(create_vector_icon("check", "#3FB950", 16))
        self.btn_desk.setCursor(Qt.PointingHandCursor)
        self.btn_desk.setFixedHeight(34)
        self.btn_desk.clicked.connect(self._toggle_selected_desk)
        footer.addWidget(self.btn_desk)

        self.btn_merge = QPushButton("  Kapitel / PDFs zusammenführen")
        self.btn_merge.setIcon(create_vector_icon("merge", "#D2A8FF", 15))
        self.btn_merge.setCursor(Qt.PointingHandCursor)
        self.btn_merge.setFixedHeight(34)
        self.btn_merge.setToolTip("Einzelne Kapitel-PDFs oder markierte Bücher inklusive Inhaltsverzeichnis zu einem Gesamtbuch zusammenführen")
        self.btn_merge.setStyleSheet("""
            QPushButton {
                background-color: #1A162B;
                color: #D2A8FF;
                border: 1px solid #483278;
                border-radius: 6px;
                font-weight: 600;
                font-size: 12px;
                padding: 4px 12px;
            }
            QPushButton:hover {
                background-color: #272042;
                border-color: #8957E5;
                color: #FFFFFF;
            }
        """)
        self.btn_merge.clicked.connect(self._on_footer_merge_clicked)
        footer.addWidget(self.btn_merge)

        self.btn_del = QPushButton("  Buch entfernen")
        self.btn_del.setIcon(create_vector_icon("trash", "#FF7B72", 15))
        self.btn_del.setCursor(Qt.PointingHandCursor)
        self.btn_del.setFixedHeight(34)
        self.btn_del.setStyleSheet("""
            QPushButton {
                background-color: #211215;
                color: #FF7B72;
                border: 1px solid #482329;
                border-radius: 6px;
                font-weight: 600;
                font-size: 12px;
                padding: 4px 12px;
            }
            QPushButton:hover {
                background-color: #381920;
                border-color: #F85149;
                color: #FFA198;
            }
        """)
        self.btn_del.clicked.connect(self._delete_selected_book)
        footer.addWidget(self.btn_del)

        main_layout.addLayout(footer)

    def load_data(self) -> None:
        """Loads books from SQLite filtered by doc_type and triggers filter application."""
        self.master_books = get_all_books(doc_type=self.doc_type_filter)
        cat_counts = get_category_counts(doc_type=self.doc_type_filter)
        total_cnt = len(self.master_books)
        self.chips_bar.populate(cat_counts, total_unique_count=total_cnt)

        # Prune cached cards that no longer exist in master_books
        current_ids = {str(b["id"]) for b in self.master_books}
        stale_ids = [bid for bid in self.cards_dict if bid not in current_ids]
        for bid in stale_ids:
            card = self.cards_dict.pop(bid)
            card.hide()
            card.deleteLater()

        self.selected_book_ids = {bid for bid in self.selected_book_ids if bid in current_ids}
        if self.selected_book_id not in current_ids:
            self.selected_book_id = None

        unit = "Studienbriefe" if self.mode == "study_scripts" else "Bücher"
        self.lbl_badge_total.setText(f"{total_cnt} {unit}")
        if self.mode == "study_scripts" and self.study_sidebar:
            self._study_folder_map = get_study_folder_book_map()
            self.study_sidebar.reload(total_cnt, self._study_folder_map, current_ids)
        self._update_merge_button_label()
        self._update_letter_bar_styles()
        self.apply_filter()

    def _on_study_folder_selected(self, folder_filter: object) -> None:
        self.active_study_folder = folder_filter
        self.apply_filter()

    def _set_view_mode(self, mode: str) -> None:
        self.view_mode = mode
        if mode == "shelf":
            self.stacked_views.setCurrentIndex(0)
            self.btn_shelf.setStyleSheet("background-color: #1F6FEB; color: #FFFFFF; font-weight: bold; border: none; border-radius: 4px; padding: 5px 12px;")
            self.btn_table.setStyleSheet("background-color: transparent; color: #8B949E; border: none; border-radius: 4px; padding: 5px 12px;")
        else:
            self.stacked_views.setCurrentIndex(1)
            self.btn_table.setStyleSheet("background-color: #1F6FEB; color: #FFFFFF; font-weight: bold; border: none; border-radius: 4px; padding: 5px 12px;")
            self.btn_shelf.setStyleSheet("background-color: transparent; color: #8B949E; border: none; border-radius: 4px; padding: 5px 12px;")
            self._populate_table()

    def _on_category_selected(self, category: str) -> None:
        self.current_category = category
        self.active_letter = "Alle"
        self._update_letter_bar_styles()
        self.apply_filter()

    def _set_search_mode(self, mode: str) -> None:
        """Sets active search mode ('meta' or 'fulltext') with smooth visual pill transition."""
        self.search_mode = mode
        if mode == "fulltext":
            self.btn_mode_fts.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1F6FEB, stop:1 #388BFD); color: #FFFFFF; font-weight: bold; border: none; border-radius: 12px; padding: 0 10px; font-size: 11px;")
            self.btn_mode_title.setStyleSheet("background-color: transparent; color: #8B949E; border: none; border-radius: 12px; padding: 0 10px; font-size: 11px; font-weight: 600;")
            self.ent_search.setPlaceholderText("🔍 Im Buchinhalt suchen (Begriffe, Definitionen)...")
            self.search_capsule.setStyleSheet("QFrame { background-color: #121A2B; border: 1px solid #388BFD; border-radius: 18px; }")
        else:
            self.btn_mode_title.setStyleSheet("background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1F6FEB, stop:1 #388BFD); color: #FFFFFF; font-weight: bold; border: none; border-radius: 12px; padding: 0 10px; font-size: 11px;")
            self.btn_mode_fts.setStyleSheet("background-color: transparent; color: #8B949E; border: none; border-radius: 12px; padding: 0 10px; font-size: 11px; font-weight: 600;")
            self.ent_search.setPlaceholderText("Suchen nach Titel, Autor, Fach... (Strg+F / Tab)")
            self.search_capsule.setStyleSheet("QFrame { background-color: #101624; border: 1px solid #23314A; border-radius: 18px; } QFrame:hover { border-color: #388BFD; }")

        self._on_search_changed(self.ent_search.text())

    def _toggle_search_mode(self) -> None:
        new_mode = "fulltext" if self.search_mode == "meta" else "meta"
        self._set_search_mode(new_mode)

    def _on_search_changed(self, text: str) -> None:
        self.search_term = text.strip()
        if self.search_term and self.active_letter != "Alle":
            self.active_letter = "Alle"
            self._update_letter_bar_styles()

        if self.search_mode == "fulltext":
            if self.search_term and len(self.search_term) >= 2:
                self.stacked_views.setCurrentIndex(2)
                self.lbl_table_count.setText("Volltext-Modus")
                if hasattr(self, "lbl_search_hits"):
                    self.lbl_search_hits.setText("Suche...")
                    self.lbl_search_hits.show()
                self._fts_debounce_timer.start()
                return
            else:
                self._fts_debounce_timer.stop()
                if hasattr(self, "lbl_search_hits"):
                    self.lbl_search_hits.hide()
                self.stacked_views.setCurrentIndex(0 if self.view_mode == "shelf" else 1)
        else:
            self._fts_debounce_timer.stop()
            self.stacked_views.setCurrentIndex(0 if self.view_mode == "shelf" else 1)

        self.apply_filter()

    def _trigger_debounced_fts(self) -> None:
        """Executes full-text query after user stopped typing."""
        if self.search_mode == "fulltext" and self.search_term and len(self.search_term) >= 2:
            self.fts_overlay.perform_search(self.search_term)
            if hasattr(self, "lbl_search_hits") and hasattr(self.fts_overlay, "lbl_hits"):
                hits_txt = self.fts_overlay.lbl_hits.text()
                self.lbl_search_hits.setText(hits_txt)
                self.lbl_search_hits.show()

    def _on_fts_open_requested(self, file_path: str, page_number: int) -> None:
        """Opens internal PDF reader safely jumped directly to the matched full-text page."""
        if not file_path or not os.path.exists(file_path):
            QMessageBox.warning(self, "Datei nicht gefunden", "Das Dokument konnte am Speicherort nicht gefunden werden.")
            return

        # Find matching book from master_books or create contextual book dictionary
        book = next((b for b in self.master_books if b.get("file_path") == file_path), None)
        if not book:
            resolved = resolve_and_heal_book_path(file_path)
            book = {
                "id": "",
                "file_path": resolved,
                "title": os.path.splitext(os.path.basename(file_path))[0],
                "author": "Unbekannt",
                "current_page": page_number,
                "page_count": 0,
                "file_size": os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            }
        else:
            resolved = resolve_and_heal_book_path(book.get("file_path", file_path), book_id=str(book.get("id", "")))
            book["file_path"] = resolved

        cfg = load_config()
        if cfg.get("use_internal_reader", True):
            dlg = PdfReaderDialog(
                book=book,
                initial_page=page_number,
                parent=self.window()
            )
            dlg.setModal(False)
            dlg.setAttribute(Qt.WA_DeleteOnClose, True)
            if book.get("id"):
                dlg.finished.connect(lambda _=None, bid=book["id"]: self._refresh_single_book(bid))
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
        else:
            open_pdf_in_edge(resolved, page=page_number)

    def _on_sort_changed(self, _index: int = 0) -> None:
        self.sort_mode = self.combo_sort.currentData() or "title_asc"
        self.apply_filter()

    def _on_letter_selected(self, letter: str) -> None:
        self.active_letter = letter
        self._update_letter_bar_styles()
        self.apply_filter()

    def _update_letter_bar_styles(self) -> None:
        # Check available letters in currently selected category
        counts_by_letter = {}
        umlaut_map = {"Ä": "A", "Ö": "O", "Ü": "U"}
        target_cat = self.current_category

        for b in self.master_books:
            if target_cat != "Alle" and target_cat not in (b.get("categories_str") or ""):
                continue
            t_clean = (b.get("title") or "").lstrip(" ([{„\"'").upper()
            first_ch = t_clean[0] if t_clean else ""
            first_ch = umlaut_map.get(first_ch, first_ch)
            if "A" <= first_ch <= "Z":
                counts_by_letter[first_ch] = counts_by_letter.get(first_ch, 0) + 1

        for ltr, btn in self._letter_buttons.items():
            if ltr == "Alle":
                total_in_cat = sum(counts_by_letter.values())
                btn.setToolTip(f"Alle {total_in_cat} Bücher anzeigen")
                btn.setEnabled(True)
            else:
                cnt = counts_by_letter.get(ltr, 0)
                btn.setEnabled(cnt > 0)
                btn.setToolTip(f"{cnt} Bücher mit '{ltr}'" if cnt > 0 else f"Keine Bücher mit '{ltr}'")

            if ltr == self.active_letter:
                btn.setStyleSheet("""
                    QPushButton {
                        background-color: #1F6FEB;
                        color: #FFFFFF;
                        border: 1px solid #58A6FF;
                        border-radius: 5px;
                        font-size: 11px;
                        font-weight: bold;
                        padding: 0px;
                    }
                """)
            elif not btn.isEnabled():
                btn.setStyleSheet("""
                    QPushButton {
                        background-color: transparent;
                        color: #384358;
                        border: none;
                        font-size: 11px;
                        font-weight: 500;
                        padding: 0px;
                    }
                """)
            else:
                btn.setStyleSheet("""
                    QPushButton {
                        background-color: #131A2B;
                        color: #94A3B8;
                        border: 1px solid #1E293B;
                        border-radius: 5px;
                        font-size: 11px;
                        font-weight: 600;
                        padding: 0px;
                    }
                    QPushButton:hover {
                        background-color: #1F293D;
                        border-color: #388BFD;
                        color: #F0F6FC;
                    }
                """)

    def apply_filter(self) -> None:
        """Instant filtering (<2ms) across category, initial letter, search term, and sort mode."""
        books = list(self.master_books)

        if self.mode == "study_scripts" and self.study_sidebar and self.active_study_folder != "all":
            if self.active_study_folder == "unassigned":
                valid_fids = {f["id"] for f in self.study_sidebar.get_all_folders()}
                books = [
                    b for b in books
                    if self._study_folder_map.get(str(b["id"])) not in valid_fids
                ]
            elif isinstance(self.active_study_folder, int):
                allowed_fids = self.study_sidebar.get_subtree_ids(self.active_study_folder)
                books = [
                    b for b in books
                    if self._study_folder_map.get(str(b["id"])) in allowed_fids
                ]

        if self.current_category != "Alle":
            target = self.current_category
            books = [b for b in books if target in (b.get("categories_str") or "")]

        if self.active_letter != "Alle":
            target_ltr = self.active_letter.upper()
            umlaut_map = {"Ä": "A", "Ö": "O", "Ü": "U"}
            filtered_by_letter = []
            for b in books:
                t_clean = (b.get("title") or "").lstrip(" ([{„\"'").upper()
                first_ch = t_clean[0] if t_clean else ""
                first_ch = umlaut_map.get(first_ch, first_ch)
                if first_ch == target_ltr:
                    filtered_by_letter.append(b)
            books = filtered_by_letter

        if self.search_term:
            terms = [t for t in self.search_term.lower().split() if t]

            def calc_relevance(b: dict) -> int:
                t = (b.get("title") or "").lower()
                a = (b.get("author") or "").lower()
                c = (b.get("categories_str") or "").lower()
                fn = os.path.basename(b.get("file_path") or "").lower()

                # Verify all search terms match somewhere
                if not all(term in t or term in a or term in c or term in fn for term in terms):
                    return -1

                score = 0
                t_words = t.split()
                a_words = a.split()

                for term in terms:
                    # 1. Exact start of title (Highest priority: e.g. typing 'P' ranks 'Physik', 'Psychologie' at top)
                    if t.startswith(term):
                        score += 50
                    # 2. Word in title starts with term
                    elif any(w.startswith(term) for w in t_words):
                        score += 25
                    # 3. Word in author starts with term (e.g. 'P' matches 'Peter Kugler')
                    elif any(w.startswith(term) for w in a_words):
                        score += 15
                    # 4. Anywhere in title
                    elif term in t:
                        score += 8
                    # 5. Anywhere in author
                    elif term in a:
                        score += 4
                    else:
                        score += 1

                return score

            scored_books = []
            for b in books:
                s = calc_relevance(b)
                if s >= 0:
                    scored_books.append((s, b))

            # If user has a search term, prioritize relevance score before fallback sorting
            if self.sort_mode == "title_asc" or not self.sort_mode:
                scored_books.sort(key=lambda item: (-item[0], (item[1].get("title") or "").lower()))
                books = [item[1] for item in scored_books]
            else:
                books = [item[1] for item in scored_books]

        # Sort filtered books according to selected sort_mode
        if self.sort_mode == "title_desc":
            books.sort(key=lambda x: (x.get("title") or "").lower(), reverse=True)
        elif self.sort_mode == "recent":
            # Primary sort by date_added (when user added/imported the book to the library),
            # with fallback to file_mtime (file modification time)
            books.sort(
                key=lambda x: float(x.get("date_added") or x.get("file_mtime") or 0.0),
                reverse=True
            )
        elif self.sort_mode == "year_desc":
            books.sort(key=lambda x: (int(x.get("year") or 0), int(x.get("edition") or 1)), reverse=True)
        elif self.sort_mode == "pages_desc":
            books.sort(key=lambda x: int(x.get("page_count") or 0), reverse=True)
        elif self.sort_mode == "author_asc":
            books.sort(key=lambda x: ((x.get("author") or "ZZZ").lower(), (x.get("title") or "").lower()))
        else:
            books.sort(key=lambda x: (x.get("title") or "").lower())

        self.filtered_books = books
        unit = "Studienbriefen" if self.mode == "study_scripts" else "Büchern"
        self.lbl_table_count.setText(f"{len(books)} von {len(self.master_books)} {unit}")
        if hasattr(self, "lbl_search_hits"):
            if self.search_term:
                self.lbl_search_hits.setText(f"{len(books)} Treffer")
                self.lbl_search_hits.show()
            else:
                self.lbl_search_hits.hide()

        if self.stacked_views.currentIndex() == 0:
            self._render_shelf_grid()
        else:
            self._populate_table()

    def _render_shelf_grid(self) -> None:
        """Starts batch rendering for the shelf grid with flicker-free updates."""
        self._shelf_batch_timer.stop()

        # Flush pending layouts -> real viewport width on first show
        QApplication.sendPostedEvents(None, QEvent.LayoutRequest)

        cols, gap, side_margin = self._calculate_shelf_geometry()
        self._current_cols = cols

        # Always reset scrollbar position to top when re-rendering new filter list
        self.shelf_scroll.verticalScrollBar().setValue(0)

        # Freeze visual painting on container during bulk layout update
        self.shelf_container.setUpdatesEnabled(False)
        try:
            self.shelf_grid.setHorizontalSpacing(gap)
            self.shelf_grid.setVerticalSpacing(18)
            self.shelf_grid.setContentsMargins(side_margin, 10, side_margin, 20)

            # Collect active book IDs for current filter
            active_ids = {str(b["id"]) for b in self.filtered_books}

            # Hide cards that are filtered out
            for bid, card in self.cards_dict.items():
                if bid not in active_ids and card.isVisible():
                    card.hide()

            # Remove layout items without hiding active cards to avoid visual flash
            while self.shelf_grid.count():
                self.shelf_grid.takeAt(0)

            if self._empty_state_widget:
                self._empty_state_widget.hide()
                self._empty_state_widget.deleteLater()
                self._empty_state_widget = None

            self._shelf_render_idx = 0
            if not self.filtered_books:
                self._empty_state_widget = self._build_empty_state_widget()
                self.shelf_grid.addWidget(self._empty_state_widget, 0, 0, 1, max(1, cols), Qt.AlignCenter)
            else:
                # Render all cards in one go to eliminate visible popping/trickling down
                self._render_next_shelf_batch(batch_size=max(len(self.filtered_books), 100))
        finally:
            self.shelf_container.setUpdatesEnabled(True)

    def _build_empty_state_widget(self) -> QFrame:
        box = QFrame()
        box.setMinimumWidth(420)
        box.setMaximumWidth(560)
        box.setStyleSheet("""
            QFrame {
                background-color: #0E1525;
                border: 1px dashed #233250;
                border-radius: 14px;
            }
        """)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(32, 32, 32, 32)
        lay.setSpacing(12)
        lay.setAlignment(Qt.AlignCenter)

        if self.mode == "study_scripts" and not self.master_books:
            title = "Noch keine Studienbriefe oder Skripte archiviert"
            sub = (
                "Ziehe PDF-Dateien einfach per Drag & Drop hierher, "
                "oder markiere Dokumente im Posteingang als ‚Studienbrief / Skript‘."
            )
        elif self.mode == "study_scripts":
            title = "Keine passenden Studienbriefe gefunden"
            sub = "Passe Suchbegriff oder Buchstabenfilter an."
        else:
            title = "Keine Bücher gefunden"
            sub = "Passe Suchbegriff, Fachbereich oder Buchstabenfilter an."

        lbl_t = QLabel(title)
        lbl_t.setFont(QFont("Segoe UI", 12, QFont.Bold))
        lbl_t.setAlignment(Qt.AlignCenter)
        lbl_t.setStyleSheet("color: #F0F6FC; border: none; background: transparent;")
        lay.addWidget(lbl_t)

        lbl_s = QLabel(sub)
        lbl_s.setWordWrap(True)
        lbl_s.setFont(QFont("Segoe UI", 9.5))
        lbl_s.setAlignment(Qt.AlignCenter)
        lbl_s.setStyleSheet("color: #8B949E; border: none; background: transparent;")
        lay.addWidget(lbl_s)

        if self.mode == "study_scripts" and not self.master_books:
            btn = QPushButton("Zum Posteingang →")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedHeight(34)
            btn.setStyleSheet("""
                QPushButton {
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1F6FEB, stop:1 #388BFD);
                    color: #FFFFFF;
                    border: none;
                    border-radius: 7px;
                    padding: 0 18px;
                    font-size: 12px;
                    font-weight: bold;
                }
                QPushButton:hover { background: #58A6FF; }
            """)
            btn.clicked.connect(self.open_inbox_requested.emit)
            lay.addWidget(btn, alignment=Qt.AlignCenter)

        return box

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            if any(u.toLocalFile().lower().endswith(".pdf") for u in event.mimeData().urls()):
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event) -> None:
        pdfs = [u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile().lower().endswith(".pdf")]
        if not pdfs:
            return
        from core.library_db import add_to_inbox
        for p in pdfs:
            add_to_inbox(p, doc_type=self.doc_type_filter)
        self.open_inbox_requested.emit()
        event.acceptProposedAction()

    def _calculate_shelf_geometry(self) -> tuple[int, int, int]:
        """Calculates optimal column count, horizontal gap, and side margin to fill width evenly."""
        # Use real viewport width if active, or query parent QStackedWidget width to prevent 2-column flicker on startup
        vp_w = self.shelf_scroll.viewport().width()
        if vp_w < 300:
            parent_stack = self.parentWidget()
            if parent_stack and parent_stack.width() > 300:
                vp_w = parent_stack.width() - 48  # Deduct margins and scrollbar padding

        avail_w = max(400, vp_w - 24)
        card_w = BookCard.CARD_WIDTH  # 176px
        min_gap = 14
        cols = max(2, min(14, (avail_w + min_gap) // (card_w + min_gap)))
        rem = avail_w - (cols * card_w)
        gap = max(min_gap, rem // max(1, cols - 1)) if cols > 1 else min_gap
        leftover = rem - (gap * (cols - 1))
        side_margin = max(8, (leftover + 24) // 2)
        return cols, gap, side_margin

    def _render_next_shelf_batch(self, batch_size: int = 60) -> None:
        if not self.filtered_books:
            return

        cols = self._current_cols or self._calculate_shelf_geometry()[0]

        start = self._shelf_render_idx
        end = min(start + batch_size, len(self.filtered_books))

        for idx in range(start, end):
            b = self.filtered_books[idx]
            bid = str(b["id"])

            if bid not in self.cards_dict:
                card = BookCard(b, self.shelf_container)
                card.clicked.connect(self._on_card_clicked)
                card.double_clicked.connect(self._on_card_double_clicked)
                card.context_menu_requested.connect(self._show_book_context_menu)
                self.cards_dict[bid] = card
            else:
                card = self.cards_dict[bid]
                card.book = b

            card.set_selected(bid in self.selected_book_ids)
            r, c = divmod(idx, cols)
            self.shelf_grid.addWidget(card, r, c)
            if not card.isVisible():
                card.show()

        self._shelf_render_idx = end
        if self._shelf_render_idx < len(self.filtered_books):
            self._shelf_batch_timer.start()
        else:
            self._shelf_batch_timer.stop()

    def _populate_table(self) -> None:
        """Populates the QTableWidget with current filtered books."""
        self.table_books.setRowCount(len(self.filtered_books))
        for r, b in enumerate(self.filtered_books):
            is_desk = bool(b.get("is_on_desk"))
            desk_str = "● Pult" if is_desk else "—"
            item_desk = QTableWidgetItem(desk_str)
            item_desk.setTextAlignment(Qt.AlignCenter)
            if is_desk:
                item_desk.setForeground(QColor("#58A6FF"))
                item_desk.setFont(QFont("Segoe UI", 9, QFont.Bold))
            else:
                item_desk.setForeground(QColor("#6E7681"))
            self.table_books.setItem(r, 0, item_desk)

            self.table_books.setItem(r, 1, QTableWidgetItem(b.get("title", "")))
            self.table_books.setItem(r, 2, QTableWidgetItem(b.get("author", "")))

            ed_str = f"{b.get('edition', 1)}. Aufl."
            item_ed = QTableWidgetItem(ed_str)
            item_ed.setTextAlignment(Qt.AlignCenter)
            self.table_books.setItem(r, 3, item_ed)

            item_p = QTableWidgetItem(str(b.get("page_count", 0)))
            item_p.setTextAlignment(Qt.AlignCenter)
            self.table_books.setItem(r, 4, item_p)

            ext_cnt = int(b.get("extract_count") or 0)
            ext_str = f"📎 {ext_cnt}" if ext_cnt > 0 else "—"
            item_ext = QTableWidgetItem(ext_str)
            item_ext.setTextAlignment(Qt.AlignCenter)
            if ext_cnt > 0:
                item_ext.setForeground(QColor("#58A6FF"))
                item_ext.setFont(QFont("Segoe UI", 9, QFont.Bold))
            else:
                item_ext.setForeground(QColor("#6E7681"))
            self.table_books.setItem(r, 5, item_ext)

            cat_str = (b.get("categories_str") or "").replace("|", "•")
            self.table_books.setItem(r, 6, QTableWidgetItem(cat_str))

    def _on_card_clicked(self, book_id: str) -> None:
        """Handles single click on a shelf book card with Explorer-like multi-selection."""
        mods = QApplication.keyboardModifiers()
        if mods & Qt.ControlModifier:
            # Ctrl+Click: Toggle individual item in/out of selection set (just like Windows Explorer)
            if book_id in self.selected_book_ids:
                self.selected_book_ids.remove(book_id)
                if self.selected_book_id == book_id:
                    self.selected_book_id = next(iter(self.selected_book_ids)) if self.selected_book_ids else None
            else:
                self.selected_book_ids.add(book_id)
                self.selected_book_id = book_id
        elif mods & Qt.ShiftModifier and self.selected_book_id:
            # Shift+Click: Range selection from last anchor
            ids_order = [str(b["id"]) for b in self.filtered_books]
            if self.selected_book_id in ids_order and book_id in ids_order:
                i1 = ids_order.index(self.selected_book_id)
                i2 = ids_order.index(book_id)
                start, end = min(i1, i2), max(i1, i2)
                for bid in ids_order[start:end + 1]:
                    self.selected_book_ids.add(bid)
            else:
                self.selected_book_ids = {book_id}
                self.selected_book_id = book_id
        else:
            # Normal click: Single selection
            self.selected_book_ids = {book_id}
            self.selected_book_id = book_id

        self._sync_card_selection_styles()
        self._update_merge_button_label()

    def _sync_card_selection_styles(self) -> None:
        for bid, card in self.cards_dict.items():
            card.set_selected(bid in self.selected_book_ids)

    def _on_table_selection_changed(self) -> None:
        if self.stacked_views.currentIndex() != 1:
            return
        rows = {idx.row() for idx in self.table_books.selectedIndexes()}
        self.selected_book_ids = {
            str(self.filtered_books[r]["id"])
            for r in rows
            if 0 <= r < len(self.filtered_books)
        }
        if len(self.selected_book_ids) == 1:
            self.selected_book_id = next(iter(self.selected_book_ids))
        self._update_merge_button_label()

    def _update_merge_button_label(self) -> None:
        cnt = len(self.selected_book_ids)
        if cnt >= 2:
            self.btn_merge.setText(f"  {cnt} ausgewählte zusammenführen")
            self.btn_del.setText(f"  {cnt} Bücher entfernen")
            self.btn_desk.setText(f"  {cnt} auf Schreibtisch")
        else:
            self.btn_merge.setText("  Kapitel / PDFs zusammenführen")
            self.btn_del.setText("  Buch entfernen")
            self.btn_desk.setText("  Auf Schreibtisch")

    def _find_sibling_books_by_title(self, book: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Finds all books in master_books that share the exact same normalized title."""
        norm_t = (book.get("title") or "").strip().lower()
        if not norm_t or len(norm_t) < 3:
            return [book]
        return [
            b for b in self.master_books
            if (b.get("title") or "").strip().lower() == norm_t
        ]

    def _on_card_double_clicked(self, book_id: str) -> None:
        self.selected_book_id = book_id
        self.selected_book_ids = {book_id}
        self._sync_card_selection_styles()
        self._launch_book(book_id)

    def _on_table_double_click(self, row: int, col: int) -> None:
        if 0 <= row < len(self.filtered_books):
            bid = str(self.filtered_books[row]["id"])
            self.selected_book_id = bid
            self.selected_book_ids = {bid}
            self._launch_book(bid)

    def _open_selected_book(self) -> None:
        bid = self._get_active_book_id()
        if bid:
            self._launch_book(bid)

    def _open_quick_look_dialog(self) -> None:
        bid = self._get_active_book_id()
        if bid:
            self.quick_look_requested.emit(bid)

    def _toggle_selected_desk(self) -> None:
        if len(self.selected_book_ids) >= 2:
            for bid in list(self.selected_book_ids):
                toggle_desk_item(bid)
            self.data_changed.emit()
            self.load_data()
            return

        bid = self._get_active_book_id()
        if bid:
            toggle_desk_item(bid)
            self.data_changed.emit()
            self.load_data()

    def _get_active_book_id(self) -> Optional[str]:
        if self.stacked_views.currentIndex() == 0:
            if self.selected_book_id:
                return self.selected_book_id
            if self.selected_book_ids:
                return next(iter(self.selected_book_ids))
            if self.filtered_books:
                return str(self.filtered_books[0]["id"])
            return None
        else:
            r = self.table_books.currentRow()
            if 0 <= r < len(self.filtered_books):
                return str(self.filtered_books[r]["id"])
            return None

    def _refresh_single_book(self, book_id: str) -> None:
        """Updates reading progress and state for a single book without rebuilding the shelf."""
        updated = get_book_by_id(book_id)
        if not updated:
            return

        # Update in master_books
        for i, b in enumerate(self.master_books):
            if str(b.get("id")) == str(book_id):
                self.master_books[i] = updated
                break

        # Update in filtered_books
        for i, b in enumerate(self.filtered_books):
            if str(b.get("id")) == str(book_id):
                self.filtered_books[i] = updated
                if self.stacked_views.currentIndex() == 1:
                    is_desk = bool(updated.get("is_on_desk"))
                    desk_str = "● Pult" if is_desk else "—"
                    item_desk = QTableWidgetItem(desk_str)
                    item_desk.setTextAlignment(Qt.AlignCenter)
                    if is_desk:
                        item_desk.setForeground(QColor("#58A6FF"))
                        item_desk.setFont(QFont("Segoe UI", 9, QFont.Bold))
                    else:
                        item_desk.setForeground(QColor("#6E7681"))
                    self.table_books.setItem(i, 0, item_desk)
                break

        bid_str = str(book_id)
        if bid_str in self.cards_dict:
            card = self.cards_dict[bid_str]
            card.update_book_data(updated)

    def _launch_book(self, book_id: str) -> None:
        book = next((b for b in self.master_books if str(b["id"]) == str(book_id)), None)
        if not book or not book.get("file_path"):
            return
        resolved = resolve_and_heal_book_path(book["file_path"], book_id=str(book_id))
        book["file_path"] = resolved
        saved_page = book.get("current_page") or 1
        cfg = load_config()
        if cfg.get("use_internal_reader", True):
            win = self.window()
            if hasattr(win, "get_open_reader"):
                existing = win.get_open_reader(str(book_id))
                if existing:
                    _, existing_dlg = existing
                    existing_dlg.showNormal()
                    existing_dlg.raise_()
                    existing_dlg.activateWindow()
                    return
            dlg = PdfReaderDialog(book, initial_page=saved_page, parent=win)
            dlg.setModal(False)
            dlg.setAttribute(Qt.WA_DeleteOnClose, True)
            dlg.finished.connect(lambda _=None, bid=book_id: self._refresh_single_book(bid))
            if hasattr(win, "register_open_reader"):
                win.register_open_reader(str(book_id), book.get("title") or "Buch", dlg)
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()
        else:
            open_pdf_in_edge(resolved, page=saved_page)

    def _edit_book_metadata(self, book_id: str) -> None:
        book = next((b for b in self.master_books if str(b["id"]) == str(book_id)), None)
        if not book:
            return

        from PySide6.QtWidgets import QDialog, QFormLayout, QLineEdit, QComboBox, QDialogButtonBox
        from core.library_db import get_db_connection
        from ai.categories import STANDARD_CATEGORIES

        dlg = QDialog(self)
        dlg.setWindowTitle("Metadaten bearbeiten")
        dlg.setMinimumWidth(420)
        dlg.setStyleSheet("""
            QDialog { background-color: #0D1117; color: #F0F6FC; }
            QLabel { color: #C9D1D9; font-size: 12px; }
            QLineEdit, QComboBox {
                background-color: #161B22; color: #F0F6FC;
                border: 1px solid #30363D; border-radius: 6px; padding: 6px 8px;
            }
        """)

        form = QFormLayout(dlg)
        form.setContentsMargins(16, 16, 16, 16)
        form.setSpacing(10)

        inp_title = QLineEdit(book.get("title") or "")
        inp_author = QLineEdit(book.get("author") or "")
        cmb_cat = QComboBox()
        cmb_cat.setEditable(True)
        extra_cats = list(getattr(self, "category_counts", {}).keys())
        cats = list(dict.fromkeys(STANDARD_CATEGORIES + [c for c in extra_cats if c != "Alle"]))
        cmb_cat.addItems(cats)
        curr_cat = (book.get("categories_str") or book.get("category") or "").split(",")[0].strip()
        if curr_cat:
            cmb_cat.setCurrentText(curr_cat)

        form.addRow("Titel:", inp_title)
        form.addRow("Autor:", inp_author)
        form.addRow("Fachbereich:", cmb_cat)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)

        if dlg.exec() != QDialog.Accepted:
            return

        new_title = inp_title.text().strip()
        new_author = inp_author.text().strip()
        new_cat = cmb_cat.currentText().strip()
        if not new_title:
            return

        conn = get_db_connection()
        with conn:
            conn.execute(
                "UPDATE books SET title = ?, author = ? WHERE id = ?;",
                (new_title, new_author or "Unbekannt", str(book_id)),
            )
            if new_cat:
                conn.execute("DELETE FROM book_categories WHERE book_id = ?;", (str(book_id),))
                conn.execute(
                    "INSERT OR IGNORE INTO book_categories (book_id, category, is_primary) VALUES (?, ?, 1);",
                    (str(book_id), new_cat),
                )

        old_card = self.cards_dict.pop(str(book_id), None)
        if old_card:
            old_card.hide()
            old_card.deleteLater()
        self.load_data()
        self.data_changed.emit()

    def _show_book_context_menu(self, book_id: str, global_pos) -> None:
        if book_id not in self.selected_book_ids:
            self.selected_book_id = book_id
            self.selected_book_ids = {book_id}
            self._sync_card_selection_styles()
            self._update_merge_button_label()

        book = next((b for b in self.master_books if str(b["id"]) == str(book_id)), None)
        if not book:
            return

        menu = QMenu(self)

        # 1. Check if multiple cards are currently selected
        if len(self.selected_book_ids) >= 2:
            sel_books = [b for b in self.master_books if str(b["id"]) in self.selected_book_ids]
            act_merge_sel = menu.addAction(
                create_vector_icon("merge", "#D2A8FF", 14),
                f"🔗 {len(sel_books)} ausgewählte Bücher zusammenführen..."
            )
            act_merge_sel.triggered.connect(lambda: self._open_merge_dialog(catalog_books=sel_books))

            act_desk_sel = menu.addAction(
                create_vector_icon("check", "#3FB950", 14),
                f"📌 {len(sel_books)} ausgewählte auf Schreibtisch umschalten"
            )
            act_desk_sel.triggered.connect(self._toggle_selected_desk)

            act_del_sel = menu.addAction(
                create_vector_icon("trash", "#FF7B72", 14),
                f"🗑️ {len(sel_books)} ausgewählte Bücher entfernen..."
            )
            act_del_sel.triggered.connect(self._delete_multiple_books_prompt)
            menu.addSeparator()

        # 2. Check if this book has multiple sibling parts in the catalog (same book title!)
        siblings = self._find_sibling_books_by_title(book)
        if len(siblings) >= 2:
            short_t = (book.get("title") or "Buch")[:36]
            act_merge_siblings = menu.addAction(
                create_vector_icon("merge", "#58A6FF", 14),
                f"🔗 Alle {len(siblings)} Teile von „{short_t}“ zusammenführen..."
            )
            act_merge_siblings.triggered.connect(lambda: self._open_merge_dialog(catalog_books=siblings))
            menu.addSeparator()

        act_ql = menu.addAction(create_vector_icon("search", "#58A6FF", 14), "Quick-Look & Details (Leertaste)")
        act_ql.triggered.connect(lambda: self.quick_look_requested.emit(book_id))

        act_edit = menu.addAction(create_vector_icon("notes", "#58A6FF", 14), "✏️ Titel, Autor & Fachbereich bearbeiten...")
        act_edit.triggered.connect(lambda: self._edit_book_metadata(book_id))

        act_open = menu.addAction(create_vector_icon("desk", "#58A6FF", 14), "PDF direkt in Edge öffnen")
        act_open.triggered.connect(lambda: self._launch_book(book_id))

        act_exp = menu.addAction(create_vector_icon("export", "#8B949E", 14), "Im Windows Explorer anzeigen")
        act_exp.triggered.connect(lambda: self._show_in_explorer(book.get("file_path", "")))

        act_extract = menu.addAction(create_vector_icon("notes", "#E3B341", 14), "Seiten / Kapitel extrahieren...")
        act_extract.triggered.connect(lambda: self._extract_book_pages(book))

        act_merge = menu.addAction(create_vector_icon("merge", "#D2A8FF", 14), "Weitere Kapitel / PDFs an dieses Buch anfügen...")
        act_merge.triggered.connect(lambda: self._open_merge_dialog(base_book=book))

        ext_cnt = int(book.get("extract_count") or 0)
        if ext_cnt > 0:
            act_show_ext = menu.addAction(create_vector_icon("bookmark", "#D2A8FF", 14), f"Angeheftete Kapitel ({ext_cnt}) anzeigen...")
            act_show_ext.triggered.connect(lambda: self.quick_look_requested.emit(book_id))

        is_on_desk = bool(book.get("is_on_desk"))
        desk_text = "Vom Schreibtisch entfernen" if is_on_desk else "Auf den Schreibtisch legen"
        desk_icon = create_vector_icon("trash", "#FF7B72", 14) if is_on_desk else create_vector_icon("check", "#3FB950", 14)
        act_desk = menu.addAction(desk_icon, desk_text)
        act_desk.triggered.connect(lambda: self._toggle_desk_action(book_id))

        menu.addSeparator()

        # Classification Switcher
        current_dtype = book.get("doc_type") or "book"
        if current_dtype == "study_script":
            if self.mode == "study_scripts" and self.study_sidebar:
                target_ids = list(self.selected_book_ids) if (book_id in self.selected_book_ids and len(self.selected_book_ids) > 1) else [book_id]
                move_label = f"📁 In Modul / Ordner verschieben ({len(target_ids)})" if len(target_ids) > 1 else "📁 In Modul / Ordner verschieben"
                folder_menu = menu.addMenu(move_label)
                all_folders = self.study_sidebar.get_all_folders()
                if all_folders:
                    for f in all_folders:
                        fid = f["id"]
                        path_txt = self.study_sidebar.get_folder_display_path(fid)
                        prefix = "📦 " if f.get("parent_id") is None and f.get("kind") == "module" else "📁 "
                        act_f = folder_menu.addAction(f"{prefix}{path_txt}")
                        act_f.triggered.connect(lambda _=False, tids=target_ids, target_fid=fid: self._assign_scripts_to_folder(tids, target_fid))
                    folder_menu.addSeparator()
                act_new_mod = folder_menu.addAction("➕ Neues Modul anlegen & zuordnen...")
                act_new_mod.triggered.connect(lambda _=False, tids=target_ids: self._create_module_and_assign(tids))
                if any(str(tid) in self._study_folder_map for tid in target_ids):
                    act_unassign = folder_menu.addAction("✖ Aus Modul / Ordner entfernen")
                    act_unassign.triggered.connect(lambda _=False, tids=target_ids: self._assign_scripts_to_folder(tids, None))

            act_reclass = menu.addAction(create_vector_icon("library", "#58A6FF", 14), "Als Fachbuch einordnen")
            act_reclass.triggered.connect(lambda: self._reclassify_doc(book_id, "book"))
        else:
            act_reclass = menu.addAction(create_vector_icon("notes", "#58A6FF", 14), "Als Studienbrief / Skript einordnen")
            act_reclass.triggered.connect(lambda: self._reclassify_doc(book_id, "study_script"))

        # Citations Submenu
        cite_menu = menu.addMenu(create_vector_icon("copy", "#58A6FF", 14), "Zitat kopieren")
        act_bib = cite_menu.addAction(create_vector_icon("copy", "#8B949E", 13), "Als BibTeX kopieren (LaTeX)")
        act_bib.triggered.connect(lambda: self._copy_citation(book, "bibtex"))
        act_apa = cite_menu.addAction(create_vector_icon("copy", "#8B949E", 13), "Als APA 7 kopieren")
        act_apa.triggered.connect(lambda: self._copy_citation(book, "apa"))
        act_md = cite_menu.addAction(create_vector_icon("copy", "#8B949E", 13), "Als Markdown-Link kopieren")
        act_md.triggered.connect(lambda: self._copy_citation(book, "md"))

        menu.addSeparator()

        # Delete Book Action
        act_del = menu.addAction(create_vector_icon("trash", "#FF7B72", 14), "Aus Katalog entfernen...")
        act_del.triggered.connect(lambda: self._delete_book_prompt(book_id))

        menu.exec(global_pos)

    def _on_table_context_menu(self, pos) -> None:
        r = self.table_books.currentRow()
        if 0 <= r < len(self.filtered_books):
            bid = str(self.filtered_books[r]["id"])
            self._show_book_context_menu(bid, self.table_books.mapToGlobal(pos))

    def _show_in_explorer(self, path: str) -> None:
        if path:
            path = resolve_and_heal_book_path(path)
        if path and os.path.exists(path):
            subprocess.run(["explorer", "/select,", os.path.normpath(path)])

    def _toggle_desk_action(self, book_id: str) -> None:
        toggle_desk_item(book_id)
        self.data_changed.emit()
        self.load_data()

    def _reclassify_doc(self, book_id: str, new_doc_type: str) -> None:
        set_book_doc_type(book_id, new_doc_type)
        if str(book_id) in self.cards_dict:
            card = self.cards_dict.pop(str(book_id))
            card.hide()
            card.deleteLater()
        self.data_changed.emit()
        self.load_data()

    def _assign_scripts_to_folder(self, book_ids: List[str], folder_id: Optional[int]) -> None:
        for bid in book_ids:
            assign_book_to_study_folder(str(bid), folder_id)
        self.load_data()

    def _create_module_and_assign(self, book_ids: List[str]) -> None:
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "Neues Modul anlegen", "Name des Moduls (z. B. Modul 3A):")
        if ok and name.strip():
            new_fid = create_study_folder(name.strip(), parent_id=None, kind="module")
            if new_fid:
                self._assign_scripts_to_folder(book_ids, new_fid)

    def _extract_book_pages(self, book: Dict[str, Any]) -> None:
        from ui.qt.dialogs.pdf_extract_dialog import PdfExtractDialog
        dlg = PdfExtractDialog(book, parent=self.window())
        if dlg.exec():
            self.data_changed.emit()
            self.load_data()

    def _on_footer_merge_clicked(self) -> None:
        """Smart handler for the footer Merge button:
        - If >=2 books are selected, merges those selected books.
        - If 1 book is selected and it has sibling parts in the catalog (same title), automatically loads all siblings!
        - Otherwise opens the Merge Studio.
        """
        if len(self.selected_book_ids) >= 2:
            sel_books = [b for b in self.master_books if str(b["id"]) in self.selected_book_ids]
            self._open_merge_dialog(catalog_books=sel_books)
            return

        bid = self._get_active_book_id()
        if bid:
            book = next((b for b in self.master_books if str(b["id"]) == str(bid)), None)
            if book:
                siblings = self._find_sibling_books_by_title(book)
                if len(siblings) >= 2:
                    self._open_merge_dialog(catalog_books=siblings)
                    return

        self._open_merge_dialog()

    def _open_merge_dialog(
        self,
        base_book: Optional[Dict[str, Any]] = None,
        catalog_books: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        from ui.qt.dialogs.pdf_merge_dialog import PdfMergeDialog
        dlg = PdfMergeDialog(
            catalog_books=catalog_books,
            default_doc_type=self.doc_type_filter,
            base_book=base_book,
            parent=self.window(),
        )
        if dlg.exec():
            self.selected_book_ids.clear()
            self.selected_book_id = None
            self.data_changed.emit()
            self.load_data()

    def _copy_citation(self, book: Dict[str, Any], fmt: str) -> None:
        from core.citations import generate_bibtex, generate_apa, generate_markdown_link
        if fmt == "bibtex":
            txt = generate_bibtex(book)
        elif fmt == "apa":
            txt = generate_apa(book)
        else:
            txt = generate_markdown_link(book)
        QApplication.clipboard().setText(txt)

    def _delete_selected_book(self) -> None:
        if len(self.selected_book_ids) >= 2:
            self._delete_multiple_books_prompt()
            return
        bid = self._get_active_book_id()
        if bid:
            self._delete_book_prompt(bid)

    def _delete_multiple_books_prompt(self) -> None:
        """Batch removal dialog for multiple selected books in the catalog."""
        ids_to_del = list(self.selected_book_ids)
        if not ids_to_del:
            return

        cnt = len(ids_to_del)
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle(f"{cnt} Bücher entfernen")
        msg_box.setIcon(QMessageBox.Question)
        msg_box.setText(f"Möchtest du wirklich die <b>{cnt} ausgewählten Bücher</b> aus dem Katalog entfernen?")
        msg_box.setInformativeText("Notizen, Lesefortschritt und Index-Daten dieser Bücher werden gelöscht.")

        chk_delete_file = QCheckBox("Auch alle zugehörigen PDF-Dateien von der Festplatte löschen")
        chk_delete_file.setStyleSheet("color: #FF7B72; font-weight: bold; margin-top: 10px;")
        msg_box.setCheckBox(chk_delete_file)

        btn_cancel = msg_box.addButton("Abbrechen", QMessageBox.RejectRole)
        btn_del = msg_box.addButton(f"{cnt} Bücher entfernen", QMessageBox.AcceptRole)
        btn_del.setStyleSheet("background-color: #DA3633; color: #FFFFFF; font-weight: bold; padding: 6px 14px; border-radius: 4px;")

        msg_box.exec()

        if msg_box.clickedButton() == btn_del:
            delete_file_disk = chk_delete_file.isChecked()
            for bid in ids_to_del:
                success, _ = delete_book(bid, delete_file=delete_file_disk)
                if success and str(bid) in self.cards_dict:
                    card = self.cards_dict.pop(str(bid))
                    card.hide()
                    card.deleteLater()

            self.selected_book_ids.clear()
            self.selected_book_id = None
            self.data_changed.emit()
            self.load_data()

    def _delete_book_prompt(self, book_id: str) -> None:
        book = next((b for b in self.master_books if str(b["id"]) == str(book_id)), None)
        if not book:
            return

        title = book.get("title", "Dieses Buch")
        file_path = book.get("file_path", "")

        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Buch entfernen")
        msg_box.setIcon(QMessageBox.Question)
        msg_box.setText(f"Möchtest du das Buch <b>{title}</b> wirklich aus dem Katalog entfernen?")
        msg_box.setInformativeText("Notizen, Lesefortschritt und Index-Daten werden gelöscht.")

        chk_delete_file = QCheckBox("Auch die PDF-Datei von der Festplatte löschen")
        chk_delete_file.setStyleSheet("color: #FF7B72; font-weight: bold; margin-top: 10px;")
        if not file_path or not os.path.isfile(file_path):
            chk_delete_file.setEnabled(False)
            chk_delete_file.setText("PDF-Datei existiert lokal nicht mehr")

        msg_box.setCheckBox(chk_delete_file)

        btn_cancel = msg_box.addButton("Abbrechen", QMessageBox.RejectRole)
        btn_del = msg_box.addButton("Aus Katalog entfernen", QMessageBox.AcceptRole)
        btn_del.setStyleSheet("background-color: #DA3633; color: #FFFFFF; font-weight: bold; padding: 6px 14px; border-radius: 4px;")

        msg_box.exec()

        if msg_box.clickedButton() == btn_del:
            delete_file_disk = chk_delete_file.isChecked()
            success, err = delete_book(book_id, delete_file=delete_file_disk)
            if success:
                if str(book_id) in self.cards_dict:
                    card = self.cards_dict.pop(str(book_id))
                    card.hide()
                    card.deleteLater()
                self.selected_book_ids.discard(str(book_id))
                if self.selected_book_id == str(book_id):
                    self.selected_book_id = None
                self.data_changed.emit()
                self.load_data()
            else:
                QMessageBox.critical(self, "Fehler beim Löschen", err or "Unbekannter Fehler.")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.stacked_views.currentIndex() == 0 and self.filtered_books:
            self._resize_timer.start()

    def _handle_debounced_resize(self) -> None:
        if self.stacked_views.currentIndex() != 0 or not self.filtered_books:
            return
        new_cols, _, _ = self._calculate_shelf_geometry()
        if new_cols != self._current_cols:
            self._render_shelf_grid()
