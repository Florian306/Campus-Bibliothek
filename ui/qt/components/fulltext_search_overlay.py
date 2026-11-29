"""Full-Text Search Results View & Interactive Preview Inspector for Campus-Bibliothek.
Groups hits logically by document with collapsible accordion cards, snippet expanders,
active selection indicators, and an instant studio-rendered page preview inspector.
"""

from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple
import os
import pymupdf
from PySide6.QtCore import Qt, Signal, QSize, QTimer, QThread
from PySide6.QtGui import QFont, QColor, QPixmap, QImage, QKeyEvent
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QScrollArea,
    QSizePolicy,
    QSplitter,
)

from ui.qt.icons import create_vector_icon, create_vector_pixmap
from core.config import load_config, save_config
from core.fulltext_search import search_fulltext, get_fts_index_stats
from core.cover_manager import get_book_cover_blob


class _FullTextSearchWorker(QThread):
    """Runs FTS5 fulltext query off the UI thread."""

    results_ready = Signal(int, str, list)  # (request_id, query, matches)

    def __init__(self, request_id: int, query: str, parent=None):
        super().__init__(parent)
        self.request_id = request_id
        self.query = query

    def run(self) -> None:
        matches = search_fulltext(self.query, limit=120)
        self.results_ready.emit(self.request_id, self.query, matches)


class HitSnippetRow(QFrame):
    """Single page match row with quick jump button, page badge, and preview selector."""

    row_clicked = Signal(object, str, int)  # (self, file_path, page_number)
    open_reader_requested = Signal(str, int)

    def __init__(self, hit_data: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.hit_data = hit_data
        self.file_path = hit_data.get("file_path", "")
        self.page_num = hit_data.get("page_number", 1)
        self.snippet_html = hit_data.get("snippet", "")
        self._is_active = False
        self._build_ui()

    def _build_ui(self) -> None:
        self.setObjectName("hitSnippetRow")
        self.setCursor(Qt.PointingHandCursor)
        self._update_style()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 12, 8)
        layout.setSpacing(10)

        # Page Badge
        self.lbl_p = QLabel(f"S. {self.page_num}")
        self.lbl_p.setAlignment(Qt.AlignCenter)
        self.lbl_p.setFont(QFont("Segoe UI", 9, QFont.Bold))
        self.lbl_p.setFixedWidth(58)
        self.lbl_p.setStyleSheet("""
            background-color: #152238;
            color: #79C0FF;
            border: 1px solid #233758;
            border-radius: 5px;
            padding: 4px 6px;
        """)
        layout.addWidget(self.lbl_p)

        # Snippet Text
        lbl_snip = QLabel(f"» {self.snippet_html} «")
        lbl_snip.setTextFormat(Qt.RichText)
        lbl_snip.setWordWrap(True)
        lbl_snip.setFont(QFont("Segoe UI", 9))
        lbl_snip.setStyleSheet("color: #C9D1D9; border: none; background: transparent; line-height: 1.45;")
        layout.addWidget(lbl_snip, stretch=1)

        # Action: Direct Open In Reader
        btn_jump = QPushButton("Öffnen ↗")
        btn_jump.setCursor(Qt.PointingHandCursor)
        btn_jump.setFixedHeight(26)
        btn_jump.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1F6FEB, stop:1 #388BFD);
                color: #FFFFFF;
                border: none;
                border-radius: 4px;
                padding: 0 10px;
                font-size: 11px;
                font-weight: bold;
            }
            QPushButton:hover {
                background: #58A6FF;
            }
        """)
        btn_jump.clicked.connect(lambda: self.open_reader_requested.emit(self.file_path, self.page_num))
        layout.addWidget(btn_jump)

    def set_active(self, active: bool) -> None:
        self._is_active = active
        self._update_style()

    def _update_style(self) -> None:
        if self._is_active:
            self.setStyleSheet("""
                QFrame#hitSnippetRow {
                    background-color: #13223A;
                    border: 1px solid #388BFD;
                    border-left: 4px solid #58A6FF;
                    border-radius: 7px;
                }
            """)
        else:
            self.setStyleSheet("""
                QFrame#hitSnippetRow {
                    background-color: #0B101B;
                    border: 1px solid #182234;
                    border-left: 3px solid transparent;
                    border-radius: 7px;
                }
                QFrame#hitSnippetRow:hover {
                    background-color: #101828;
                    border-color: #2D4263;
                }
            """)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.row_clicked.emit(self, self.file_path, self.page_num)
        super().mousePressEvent(event)


class BookGroupAccordionItem(QFrame):
    """Group card representing all matches within a specific book with collapsible hit list."""

    preview_requested = Signal(object, str, int)  # (row_widget, file_path, page_num)
    open_requested = Signal(str, int)

    def __init__(self, book_title: str, book_data: Dict[str, Any], hits: List[Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.book_title = book_title
        self.book_data = book_data
        self.hits = hits
        self._is_expanded = True
        self.row_widgets: List[HitSnippetRow] = []
        self._build_ui()

    def _build_ui(self) -> None:
        self.setObjectName("bookGroupItem")
        self.setStyleSheet("""
            QFrame#bookGroupItem {
                background-color: #0E1524;
                border: 1px solid #1C273C;
                border-radius: 10px;
            }
        """)

        main_vbox = QVBoxLayout(self)
        main_vbox.setContentsMargins(14, 12, 14, 12)
        main_vbox.setSpacing(10)

        # Header Row
        header_widget = QWidget()
        header_widget.setCursor(Qt.PointingHandCursor)
        h_lay = QHBoxLayout(header_widget)
        h_lay.setContentsMargins(0, 0, 0, 0)
        h_lay.setSpacing(14)

        # Thumbnail
        thumb_lbl = QLabel()
        thumb_lbl.setFixedSize(42, 58)
        thumb_lbl.setAlignment(Qt.AlignCenter)
        thumb_lbl.setStyleSheet("""
            background-color: #080C14;
            border: 1px solid #1F2C44;
            border-radius: 5px;
        """)

        book_id = self.book_data.get("book_id")
        loaded_thumb = False
        if book_id:
            try:
                blob = get_book_cover_blob(book_id)
                if blob:
                    pm = QPixmap()
                    if pm.loadFromData(blob):
                        thumb_lbl.setPixmap(pm.scaled(42, 58, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
                        loaded_thumb = True
            except Exception:
                pass
        if not loaded_thumb:
            thumb_lbl.setPixmap(create_vector_pixmap("book", "#58A6FF", 20))
        h_lay.addWidget(thumb_lbl)

        # Meta info
        meta_box = QVBoxLayout()
        meta_box.setSpacing(3)
        lbl_t = QLabel(self.book_title)
        lbl_t.setFont(QFont("Segoe UI", 10, QFont.Bold))
        lbl_t.setStyleSheet("color: #FFFFFF; border: none; background: transparent;")
        meta_box.addWidget(lbl_t)

        author_str = self.book_data.get("author", "Unbekannter Autor")
        year_str = f" · {self.book_data.get('year')}" if self.book_data.get("year") else ""
        lbl_sub = QLabel(f"von {author_str}{year_str}")
        lbl_sub.setFont(QFont("Segoe UI", 8))
        lbl_sub.setStyleSheet("color: #8B949E; border: none; background: transparent;")
        meta_box.addWidget(lbl_sub)
        h_lay.addLayout(meta_box, stretch=1)

        # Hit count pill badge
        count_pill = QLabel(f"{len(self.hits)} Fundstelle{'n' if len(self.hits) > 1 else ''}")
        count_pill.setFont(QFont("Segoe UI", 9, QFont.Bold))
        count_pill.setStyleSheet("""
            background-color: #121D30;
            color: #58A6FF;
            border: 1px solid #1F365A;
            border-radius: 12px;
            padding: 4px 12px;
        """)
        h_lay.addWidget(count_pill)

        self.btn_toggle = QPushButton("▼")
        self.btn_toggle.setFixedSize(24, 24)
        self.btn_toggle.setStyleSheet("background: transparent; color: #8B949E; border: none; font-size: 11px;")
        self.btn_toggle.clicked.connect(self._toggle_expanded)
        h_lay.addWidget(self.btn_toggle)

        header_widget.mousePressEvent = lambda e: self._toggle_expanded()
        main_vbox.addWidget(header_widget)

        # Collapsible Container for hits
        self.hits_container = QWidget()
        self.hits_layout = QVBoxLayout(self.hits_container)
        self.hits_layout.setContentsMargins(6, 4, 6, 4)
        self.hits_layout.setSpacing(6)

        for h in self.hits:
            row = HitSnippetRow(h)
            row.row_clicked.connect(self.preview_requested.emit)
            row.open_reader_requested.connect(self.open_requested.emit)
            self.hits_layout.addWidget(row)
            self.row_widgets.append(row)

        main_vbox.addWidget(self.hits_container)

    def _toggle_expanded(self) -> None:
        self.set_expanded(not self._is_expanded)

    def set_expanded(self, expanded: bool) -> None:
        self._is_expanded = expanded
        self.hits_container.setVisible(self._is_expanded)
        self.btn_toggle.setText("▼" if self._is_expanded else "▶")


class _PageRenderWorker(QThread):
    """Background worker rendering a PDF page with search highlights without blocking UI."""

    rendered = Signal(int, object, object, int)  # (request_id, QImage | None, first_hit_y_ratio | None, hit_count)
    failed = Signal(int, str)

    def __init__(self, request_id: int, file_path: str, page_num: int, search_term: str, dark_inverted: bool, parent=None):
        super().__init__(parent)
        self.request_id = request_id
        self.file_path = file_path
        self.page_num = page_num
        self.search_term = search_term
        self.dark_inverted = dark_inverted

    def run(self) -> None:
        try:
            doc = pymupdf.open(self.file_path)
            idx = max(0, min(self.page_num - 1, doc.page_count - 1))
            page = doc.load_page(idx)
            page_h = max(1.0, float(page.rect.height))
            first_hit_ratio: Optional[float] = None
            hit_count = 0

            if self.search_term and len(self.search_term.strip()) >= 2:
                for w in self.search_term.strip().split():
                    clean_w = w.strip('",*.')
                    if len(clean_w) >= 2:
                        rects = page.search_for(clean_w)
                        hit_count += len(rects)
                        for r in rects:
                            if first_hit_ratio is None or (r.y0 / page_h) < first_hit_ratio:
                                first_hit_ratio = max(0.0, min(1.0, r.y0 / page_h))
                            annot = page.add_highlight_annot(r)
                            annot.set_colors(stroke=(0.2, 0.55, 1.0))
                            annot.update()

            mat = pymupdf.Matrix(2.0, 2.0)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            if self.dark_inverted:
                pix.invert_irect()
                # Re-invert embedded image rects so photos/illustrations keep natural colors
                page_area = max(1.0, float(pix.width * pix.height))
                pix_bounds = pymupdf.IRect(0, 0, pix.width, pix.height)
                for img_info in page.get_image_info():
                    bbox = img_info.get("bbox")
                    if not bbox:
                        continue
                    irect = (pymupdf.Rect(bbox) * mat).irect & pix_bounds
                    if irect.is_empty or irect.width < 20 or irect.height < 20:
                        continue
                    # Skip full-page scanned backgrounds so scanned books still invert
                    if (irect.width * irect.height) / page_area > 0.85:
                        continue
                    pix.invert_irect(irect)

            img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
            doc.close()
            self.rendered.emit(self.request_id, img, first_hit_ratio, hit_count)
        except Exception as e:
            self.failed.emit(self.request_id, str(e))


class FullTextPagePreviewInspector(QFrame):
    """Right-side preview inspector showing rendered studio PDF page snapshot with search highlights."""

    open_in_reader = Signal(str, int)
    prev_hit_requested = Signal()
    next_hit_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._current_path = ""
        self._current_page = 1
        self._current_term = ""
        try:
            self._dark_inverted = bool(getattr(load_config(), "preview_dark_mode", False))
        except Exception:
            self._dark_inverted = False
        self._zoom_factor = 1.0
        self._raw_pixmap: Optional[QPixmap] = None
        self._first_hit_ratio: Optional[float] = None
        self._request_id = 0
        self._render_worker: Optional[_PageRenderWorker] = None
        self._page_cache: "OrderedDict[Tuple[str, int, str, bool], Tuple[QPixmap, Optional[float], int]]" = OrderedDict()
        self._build_ui()

    def _build_ui(self) -> None:
        self.setStyleSheet("""
            QFrame {
                background-color: #070B12;
                border-left: 1px solid #1A2438;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        # Top Bar
        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)
        self.lbl_head = QLabel("Seitenvorschau")
        self.lbl_head.setFont(QFont("Segoe UI", 9, QFont.Bold))
        self.lbl_head.setStyleSheet("color: #F0F6FC; border: none; background: transparent;")
        top_bar.addWidget(self.lbl_head)
        top_bar.addStretch()

        nav_btn_style = """
            QPushButton {
                background-color: #121A2B;
                color: #C9D1D9;
                border: 1px solid #23314A;
                border-radius: 5px;
                padding: 0 8px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #1A253E;
                color: #FFFFFF;
                border-color: #388BFD;
            }
        """

        self.btn_prev_hit = QPushButton("◀")
        self.btn_prev_hit.setToolTip("Vorherige Fundstelle (↑)")
        self.btn_prev_hit.setCursor(Qt.PointingHandCursor)
        self.btn_prev_hit.setFixedSize(28, 28)
        self.btn_prev_hit.setStyleSheet(nav_btn_style)
        self.btn_prev_hit.clicked.connect(self.prev_hit_requested.emit)
        top_bar.addWidget(self.btn_prev_hit)

        self.btn_next_hit = QPushButton("▶")
        self.btn_next_hit.setToolTip("Nächste Fundstelle (↓)")
        self.btn_next_hit.setCursor(Qt.PointingHandCursor)
        self.btn_next_hit.setFixedSize(28, 28)
        self.btn_next_hit.setStyleSheet(nav_btn_style)
        self.btn_next_hit.clicked.connect(self.next_hit_requested.emit)
        top_bar.addWidget(self.btn_next_hit)

        self.btn_zoom_out = QPushButton("−")
        self.btn_zoom_out.setToolTip("Verkleinern")
        self.btn_zoom_out.setCursor(Qt.PointingHandCursor)
        self.btn_zoom_out.setFixedSize(28, 28)
        self.btn_zoom_out.setStyleSheet(nav_btn_style)
        self.btn_zoom_out.clicked.connect(lambda: self._adjust_zoom(-0.2))
        top_bar.addWidget(self.btn_zoom_out)

        self.btn_zoom_fit = QPushButton("Fit")
        self.btn_zoom_fit.setToolTip("An Breite anpassen")
        self.btn_zoom_fit.setCursor(Qt.PointingHandCursor)
        self.btn_zoom_fit.setFixedHeight(28)
        self.btn_zoom_fit.setStyleSheet(nav_btn_style)
        self.btn_zoom_fit.clicked.connect(lambda: self._set_zoom(1.0))
        top_bar.addWidget(self.btn_zoom_fit)

        self.btn_zoom_in = QPushButton("+")
        self.btn_zoom_in.setToolTip("Vergrößern")
        self.btn_zoom_in.setCursor(Qt.PointingHandCursor)
        self.btn_zoom_in.setFixedSize(28, 28)
        self.btn_zoom_in.setStyleSheet(nav_btn_style)
        self.btn_zoom_in.clicked.connect(lambda: self._adjust_zoom(0.2))
        top_bar.addWidget(self.btn_zoom_in)

        # Dark Invert Toggle
        self.btn_invert = QPushButton("☀️ Hell" if self._dark_inverted else "🌙 Dunkel")
        self.btn_invert.setCursor(Qt.PointingHandCursor)
        self.btn_invert.setFixedHeight(28)
        self.btn_invert.setStyleSheet("""
            QPushButton {
                background-color: #121A2B;
                color: #8B949E;
                border: 1px solid #23314A;
                border-radius: 5px;
                padding: 0 10px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #1A253E;
                color: #FFFFFF;
                border-color: #388BFD;
            }
        """)
        self.btn_invert.clicked.connect(self._toggle_invert)
        top_bar.addWidget(self.btn_invert)

        self.btn_open = QPushButton("Im Reader öffnen ↗")
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.setFixedHeight(28)
        self.btn_open.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1F6FEB, stop:1 #388BFD);
                color: #FFFFFF;
                border: none;
                border-radius: 5px;
                padding: 0 12px;
                font-size: 11px;
                font-weight: bold;
            }
            QPushButton:hover { background: #58A6FF; }
        """)
        self.btn_open.clicked.connect(self._on_open_clicked)
        top_bar.addWidget(self.btn_open)
        layout.addLayout(top_bar)

        # Page Snapshot Scroll Area (Studio Canvas Background)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setStyleSheet("""
            QScrollArea {
                border: 1px solid #141C2E;
                border-radius: 10px;
                background-color: #06080F;
            }
        """)

        # Canvas container with margins to give page a centered floating sheet look
        self.canvas_widget = QWidget()
        self.canvas_widget.setStyleSheet("background-color: #06080F;")
        canv_lay = QVBoxLayout(self.canvas_widget)
        canv_lay.setContentsMargins(18, 18, 18, 18)
        canv_lay.setAlignment(Qt.AlignCenter)

        self.lbl_page_render = QLabel()
        self.lbl_page_render.setAlignment(Qt.AlignCenter)
        self.lbl_page_render.setStyleSheet("""
            background-color: #FFFFFF;
            border: 1px solid #23314A;
            border-radius: 4px;
        """)
        self.lbl_page_render.setText("Wähle einen Treffer aus,\num die Buchseite hier in hoher Auflösung anzuzeigen.")
        canv_lay.addWidget(self.lbl_page_render)

        self.scroll.setWidget(self.canvas_widget)
        layout.addWidget(self.scroll, stretch=1)

    def _toggle_invert(self) -> None:
        self._dark_inverted = not self._dark_inverted
        self.btn_invert.setText("☀️ Hell" if self._dark_inverted else "🌙 Dunkel")
        try:
            cfg = load_config()
            cfg.preview_dark_mode = self._dark_inverted
            save_config(cfg)
        except Exception:
            pass
        if self._current_path:
            self.load_page_preview(self._current_path, self._current_page, self._current_term)

    def _adjust_zoom(self, delta: float) -> None:
        self._set_zoom(self._zoom_factor + delta)

    def _set_zoom(self, factor: float) -> None:
        self._zoom_factor = max(0.6, min(2.2, round(factor, 2)))
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAsNeeded if self._zoom_factor > 1.0 else Qt.ScrollBarAlwaysOff
        )
        self._apply_scaled_pixmap()

    def load_page_preview(self, file_path: str, page_num: int, search_term: str = "") -> None:
        self._current_path = file_path
        self._current_page = page_num
        self._current_term = search_term
        self.lbl_head.setText(f"Vorschau: Seite {page_num}")

        if not file_path or not os.path.exists(file_path):
            self._raw_pixmap = None
            self._first_hit_ratio = None
            self.lbl_page_render.setStyleSheet("background-color: transparent; color: #8B949E;")
            self.lbl_page_render.setText("Dokument am Speicherort nicht gefunden")
            return

        cache_key = (file_path, page_num, search_term.strip(), self._dark_inverted)
        if cache_key in self._page_cache:
            self._page_cache.move_to_end(cache_key)
            pm, hit_ratio, hit_count = self._page_cache[cache_key]
            self._update_preview_header(page_num, hit_count)
            self._raw_pixmap = pm
            self._first_hit_ratio = hit_ratio
            self._apply_scaled_pixmap()
            self.lbl_page_render.setStyleSheet("""
                border: 1px solid #2A3954;
                border-radius: 6px;
                background-color: #0B101B;
            """)
            QTimer.singleShot(0, self._scroll_to_hit)
            return

        self._request_id += 1
        req_id = self._request_id
        self.lbl_head.setText(f"Vorschau: Seite {page_num} (lädt...)")

        worker = _PageRenderWorker(req_id, file_path, page_num, search_term, self._dark_inverted, self)
        worker.rendered.connect(self._on_page_rendered)
        worker.failed.connect(self._on_page_failed)
        worker.finished.connect(worker.deleteLater)
        self._render_worker = worker
        worker.start()

    def _update_preview_header(self, page_num: int, hit_count: int) -> None:
        if hit_count > 0:
            self.lbl_head.setText(f"Vorschau: Seite {page_num} · {hit_count} Treffer")
        else:
            self.lbl_head.setText(f"Vorschau: Seite {page_num}")

    def _on_page_rendered(self, request_id: int, img: Optional[QImage], first_hit_ratio: Optional[float], hit_count: int) -> None:
        if request_id != self._request_id or img is None:
            return
        self._update_preview_header(self._current_page, hit_count)
        pm = QPixmap.fromImage(img)
        cache_key = (self._current_path, self._current_page, self._current_term.strip(), self._dark_inverted)
        self._page_cache[cache_key] = (pm, first_hit_ratio, hit_count)
        while len(self._page_cache) > 24:
            self._page_cache.popitem(last=False)

        self._raw_pixmap = pm
        self._first_hit_ratio = first_hit_ratio
        self._apply_scaled_pixmap()
        self.lbl_page_render.setStyleSheet("""
            border: 1px solid #2A3954;
            border-radius: 6px;
            background-color: #0B101B;
        """)
        QTimer.singleShot(0, self._scroll_to_hit)

    def _on_page_failed(self, request_id: int, err: str) -> None:
        if request_id != self._request_id:
            return
        self._raw_pixmap = None
        self._first_hit_ratio = None
        self.lbl_head.setText(f"Vorschau: Seite {self._current_page}")
        self.lbl_page_render.setStyleSheet("background-color: transparent; color: #8B949E;")
        self.lbl_page_render.setText(f"Vorschau konnte nicht gerendert werden:\n{err}")

    def _scroll_to_hit(self) -> None:
        vbar = self.scroll.verticalScrollBar()
        if self._first_hit_ratio is None or not self._raw_pixmap:
            vbar.setValue(0)
            return
        pm = self.lbl_page_render.pixmap()
        pm_h = pm.height() if pm and not pm.isNull() else self.lbl_page_render.height()
        vp_h = self.scroll.viewport().height()
        target_y = int(self._first_hit_ratio * pm_h - vp_h * 0.25)
        vbar.setValue(max(0, min(vbar.maximum(), target_y)))

    def _apply_scaled_pixmap(self) -> None:
        if not self._raw_pixmap or self._raw_pixmap.isNull():
            return
        avail_w = max(280, int((self.scroll.viewport().width() - 40) * self._zoom_factor))
        scaled = self._raw_pixmap.scaledToWidth(avail_w, Qt.SmoothTransformation)
        self.lbl_page_render.setPixmap(scaled)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_scaled_pixmap()

    def _on_open_clicked(self) -> None:
        if self._current_path:
            self.open_in_reader.emit(self._current_path, self._current_page)


class FullTextSearchOverlay(QWidget):
    """Full-page overlay container displaying book-grouped full-text search results and side preview."""

    open_reader_requested = Signal(str, int)  # (file_path, page_number)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active_row: Optional[HitSnippetRow] = None
        self._all_rows: List[HitSnippetRow] = []
        self._accordions: List[BookGroupAccordionItem] = []
        self._all_expanded = True
        self._last_query = ""
        self._search_req_id = 0
        self._search_worker: Optional[_FullTextSearchWorker] = None
        self.setFocusPolicy(Qt.StrongFocus)
        self._build_ui()

    def _build_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(10)

        # Stats & Header bar
        self.header_frame = QFrame()
        self.header_frame.setStyleSheet("""
            QFrame {
                background-color: #0E1522;
                border: 1px solid #1E2B42;
                border-radius: 8px;
            }
        """)
        h_lay = QHBoxLayout(self.header_frame)
        h_lay.setContentsMargins(14, 8, 14, 8)

        self.lbl_info = QLabel("🔍 Volltext-Suche in allen archivierten Buchseiten")
        self.lbl_info.setFont(QFont("Segoe UI", 9, QFont.Bold))
        self.lbl_info.setStyleSheet("color: #C9D1D9; border: none; background: transparent;")
        h_lay.addWidget(self.lbl_info)
        h_lay.addStretch()

        self.lbl_hits = QLabel("0 Fundstellen")
        self.lbl_hits.setFont(QFont("Segoe UI", 9, QFont.Bold))
        self.lbl_hits.setStyleSheet("color: #58A6FF; border: none; background: transparent;")
        h_lay.addWidget(self.lbl_hits)

        self.btn_toggle_all = QPushButton("Alle zuklappen")
        self.btn_toggle_all.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_all.setFixedHeight(24)
        self.btn_toggle_all.setStyleSheet("""
            QPushButton {
                background-color: #121A2B;
                color: #8B949E;
                border: 1px solid #23314A;
                border-radius: 5px;
                padding: 0 10px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #1A253E;
                color: #FFFFFF;
                border-color: #388BFD;
            }
        """)
        self.btn_toggle_all.clicked.connect(self._toggle_all_accordions)
        h_lay.addWidget(self.btn_toggle_all)

        main_layout.addWidget(self.header_frame)

        # Splitter: Left Result Cards, Right Page Preview Inspector
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setStyleSheet("""
            QSplitter::handle {
                background-color: #1A2436;
                width: 2px;
            }
        """)

        # Left Scroll area for grouped hit results
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { border: none; background-color: transparent; }")

        self.results_container = QWidget()
        self.results_container.setStyleSheet("background-color: transparent;")
        self.results_layout = QVBoxLayout(self.results_container)
        self.results_layout.setContentsMargins(0, 4, 8, 12)
        self.results_layout.setSpacing(10)

        self.scroll.setMinimumWidth(360)
        self.scroll.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.results_container.setMinimumWidth(0)
        self.scroll.setWidget(self.results_container)
        self.splitter.addWidget(self.scroll)

        # Right Preview Inspector
        self.preview_inspector = FullTextPagePreviewInspector()
        self.preview_inspector.setMinimumWidth(380)
        self.preview_inspector.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.preview_inspector.open_in_reader.connect(self._on_jump_requested)
        self.preview_inspector.prev_hit_requested.connect(lambda: self._navigate_hit(-1))
        self.preview_inspector.next_hit_requested.connect(lambda: self._navigate_hit(1))
        self.splitter.addWidget(self.preview_inspector)

        self.splitter.setStretchFactor(0, 5)
        self.splitter.setStretchFactor(1, 5)
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, False)
        self.splitter.setSizes([580, 520])
        main_layout.addWidget(self.splitter, stretch=1)

    def perform_search(self, query: str) -> None:
        """Executes full-text query asynchronously and renders grouped accordion cards."""
        self._last_query = query.strip()
        self._search_req_id += 1
        req_id = self._search_req_id

        clean_q = self._last_query
        if not clean_q or len(clean_q) < 2:
            self._clear_results()
            self.lbl_hits.setText("Suchbegriff eingeben...")
            return

        self.lbl_hits.setText("Suche...")
        worker = _FullTextSearchWorker(req_id, clean_q, self)
        worker.results_ready.connect(self._on_search_results)
        worker.finished.connect(worker.deleteLater)
        self._search_worker = worker
        worker.start()

    def _clear_results(self) -> None:
        self._active_row = None
        self._all_rows.clear()
        self._accordions.clear()
        while self.results_layout.count() > 0:
            item = self.results_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

    def _on_search_results(self, req_id: int, clean_q: str, matches: list) -> None:
        if req_id != self._search_req_id:
            return
        self._clear_results()
        self._all_expanded = False
        self.btn_toggle_all.setText("Alle aufklappen")
        self.lbl_hits.setText(f"{len(matches)} Fundstellen")

        if not matches:
            lbl_empty = QLabel(
                f"Keine Textpassagen für «{clean_q}» im Volltext-Index gefunden.\n\n"
                "💡 Tipp: Öffne den 'Scan & Sync' Tab und klicke auf 'Index aktualisieren',\n"
                "um alle Buchseiten für die sekundenschnelle Volltextsuche einzulesen."
            )
            lbl_empty.setAlignment(Qt.AlignCenter)
            lbl_empty.setFont(QFont("Segoe UI", 10))
            lbl_empty.setStyleSheet("color: #8B949E; line-height: 1.5; padding: 40px;")
            self.results_layout.addWidget(lbl_empty)
            return

        # Group matches by book_id / title
        grouped: Dict[str, Dict[str, Any]] = {}
        for m in matches:
            b_key = str(m.get("book_id") or m.get("title"))
            if b_key not in grouped:
                grouped[b_key] = {
                    "title": m.get("title", "Unbekannt"),
                    "book_data": m,
                    "hits": [],
                }
            grouped[b_key]["hits"].append(m)

        first_row_widget = None
        first_hit = None
        self.results_container.setUpdatesEnabled(False)
        try:
            for idx, b_info in enumerate(grouped.values()):
                # Sort hits chronologically by page number within each book
                b_info["hits"].sort(key=lambda h: int(h.get("page_number") or 1))
                accordion = BookGroupAccordionItem(
                    b_info["title"],
                    b_info["book_data"],
                    b_info["hits"]
                )
                if idx > 0:
                    accordion.set_expanded(False)
                accordion.preview_requested.connect(self._on_row_selected)
                accordion.open_requested.connect(self._on_jump_requested)
                self.results_layout.addWidget(accordion)
                self._accordions.append(accordion)
                self._all_rows.extend(accordion.row_widgets)
                if not first_row_widget and accordion.row_widgets:
                    first_row_widget = accordion.row_widgets[0]
                    first_hit = b_info["hits"][0]

            self.results_layout.addStretch()
        finally:
            self.results_container.setUpdatesEnabled(True)
        self.results_container.adjustSize()
        self.scroll.verticalScrollBar().setValue(0)

        # Highlight & load first hit
        if first_row_widget and first_hit and first_hit.get("file_path"):
            self._on_row_selected(first_row_widget, first_hit["file_path"], first_hit.get("page_number", 1))

    def _on_row_selected(self, row_widget: HitSnippetRow, file_path: str, page_num: int) -> None:
        if self._active_row and self._active_row != row_widget:
            try:
                self._active_row.set_active(False)
            except Exception:
                pass
        self._active_row = row_widget
        row_widget.set_active(True)
        self.scroll.ensureWidgetVisible(row_widget, 0, 40)
        self.preview_inspector.load_page_preview(file_path, page_num, search_term=self._last_query)

    def _toggle_all_accordions(self) -> None:
        self._all_expanded = not self._all_expanded
        for acc in self._accordions:
            acc.set_expanded(self._all_expanded)
        self.btn_toggle_all.setText("Alle zuklappen" if self._all_expanded else "Alle aufklappen")

    def _navigate_hit(self, delta: int) -> None:
        if not self._all_rows:
            return
        if self._active_row in self._all_rows:
            idx = self._all_rows.index(self._active_row)
            new_idx = max(0, min(len(self._all_rows) - 1, idx + delta))
        else:
            new_idx = 0
        target = self._all_rows[new_idx]
        # Ensure parent accordion is expanded before scrolling to the hit
        for acc in self._accordions:
            if target in acc.row_widgets and not acc._is_expanded:
                acc.set_expanded(True)
                break
        self._on_row_selected(target, target.file_path, target.page_number)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key_Up:
            self._navigate_hit(-1)
            event.accept()
            return
        if event.key() == Qt.Key_Down:
            self._navigate_hit(1)
            event.accept()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self._active_row:
            self._on_jump_requested(self._active_row.file_path, self._active_row.page_number)
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_jump_requested(self, file_path: str, page_num: int) -> None:
        self.open_reader_requested.emit(file_path, page_num)
