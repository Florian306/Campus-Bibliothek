import os
import re
import time
import subprocess
from typing import Any, Dict, List, Optional, Tuple
from PySide6.QtCore import Qt, QThread, Signal, QSize, QPointF, QPoint, QRect, QRectF, QEvent, QTimer
from PySide6.QtGui import QFont, QColor, QKeySequence, QShortcut, QPainter, QPen, QBrush, QPolygonF
try:
    from PySide6.QtPdf import QPdfDocument, QPdfSearchModel
    from PySide6.QtPdfWidgets import QPdfView
    HAS_QT_PDF = True
except (ImportError, ModuleNotFoundError):
    QPdfDocument = None
    QPdfSearchModel = None
    QPdfView = None
    HAS_QT_PDF = False
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QPlainTextEdit,
    QTextEdit,
    QLineEdit,
    QSpinBox,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QHeaderView,
    QWidget,
    QFrame,
    QScrollArea,
    QApplication,
    QMessageBox,
    QTabWidget,
    QListWidget,
    QListWidgetItem,
    QGraphicsColorizeEffect,
    QGraphicsEffect,
    QMenu,
    QProgressBar,
    QStackedWidget,
)

from core.library_db import (
    update_reading_progress,
    get_book_notes,
    add_book_note,
    delete_book_note,
    open_pdf_in_edge,
    get_book_bookmarks,
    toggle_book_bookmark,
    is_page_bookmarked,
    resolve_and_heal_book_path,
)
from ai.pdf_extractor import extract_pdf_toc, _TOC_CACHE
from ai.tutor_engine import _resolve_model
from core.academic_dictionary import translate_text, lookup_dictionary, normalize_academic_text
from ui.qt.theme import NoFocusItemDelegate
from ui.qt.icons import create_vector_icon, create_vector_pixmap


class PdfSelectionOverlay(QWidget):
    """Transparent overlay atop QPdfView viewport using native QtPdf text-flow selection."""

    text_selected = Signal(str)

    def __init__(self, parent_view: Optional[QWidget] = None):
        super().__init__(parent_view)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setCursor(Qt.IBeamCursor)

        self._is_selecting = False
        self._sel_page = -1
        self._start_pt: Optional[QPointF] = None
        self._sel_polys: List[QPolygonF] = []
        self._selected_text = ""

    def clear_selection(self) -> None:
        self._is_selecting = False
        self._sel_page = -1
        self._start_pt = None
        self._sel_polys = []
        self._selected_text = ""
        self.update()

    def get_selected_text(self) -> str:
        return self._selected_text

    def paintEvent(self, event) -> None:
        if not self._sel_polys or self._sel_page < 0:
            return
        dlg = self.window()
        if not hasattr(dlg, "_pdf_polys_to_viewport"):
            return
        mapped = dlg._pdf_polys_to_viewport(self._sel_page, self._sel_polys)
        if not mapped:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        # Modern translucent text highlight with soft rounded edges
        painter.setBrush(QBrush(QColor(56, 139, 253, 90)))
        for rect in mapped:
            painter.drawRoundedRect(rect.adjusted(-1.0, 0.5, 1.0, -0.5), 2.5, 2.5)

    def _update_selection(self, pos: QPoint) -> None:
        dlg = self.window()
        if self._start_pt is None or not hasattr(dlg, "_viewport_to_pdf"):
            return
        hit = dlg._viewport_to_pdf(pos, force_page=self._sel_page)
        if not hit:
            return
        _, end_pt = hit
        try:
            sel = dlg.doc.getSelection(self._sel_page, self._start_pt, end_pt)
            self._sel_polys = list(sel.bounds()) if sel and sel.isValid() else []
            self._selected_text = sel.text().strip() if sel and sel.isValid() else ""
        except Exception:
            self._sel_polys = []
            self._selected_text = ""
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clear_selection()
            dlg = self.window()
            hit = dlg._viewport_to_pdf(event.pos()) if hasattr(dlg, "_viewport_to_pdf") else None
            if hit:
                self._sel_page, self._start_pt = hit
                self._is_selecting = True
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._is_selecting:
            self._update_selection(event.pos())
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._is_selecting:
            self._is_selecting = False
            self._update_selection(event.pos())
            if self._selected_text:
                self.text_selected.emit(self._selected_text)
                dlg = self.window()
                if hasattr(dlg, "_on_text_selection_finished"):
                    dlg._on_text_selection_finished(self._selected_text)
            else:
                self.clear_selection()
            event.accept()
        elif event.button() == Qt.RightButton:
            dlg = self.window()
            if hasattr(dlg, "_show_selection_context_menu"):
                dlg._show_selection_context_menu(event.globalPosition().toPoint(), self._selected_text)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        # Forward scrolling to the PDF view
        event.ignore()


class AiExplainerWorker(QThread):
    finished_explanation = Signal(str)
    error_occurred = Signal(str)

    def __init__(self, book_title: str, text_to_explain: str, prompt_mode: str = "explain", parent=None):
        super().__init__(parent)
        self.book_title = book_title
        self.text_to_explain = text_to_explain
        self.prompt_mode = prompt_mode

    def run(self):
        try:
            from core.config import load_config
            cfg = load_config()
            provider, model_name = _resolve_model()
            api_key = cfg.get("api_key", "")

            if self.prompt_mode == "summarize":
                system_prompt = (
                    "Du bist ein exzellenter Universitätsprofessor und Didaktiker. "
                    "Fasse den folgenden Lehrbuchauszug prägnant in 3-5 klaren Stichpunkten und einer Kernbotschaft zusammen. "
                    "Verwende sauberes Deutsch und Markdown."
                )
            else:
                system_prompt = (
                    "Du bist ein hilfsbereiter KI-Tutor für Studierende. "
                    "Erkläre den folgenden Fachbegriff oder Buchabschnitt verständlich, anschaulich und präzise. "
                    "Bringe falls hilfreich ein kurzes, einprägsames Praxisbeispiel. Verwende sauberes Deutsch und Markdown."
                )

            user_prompt = f"Fachbuch: {self.book_title}\n\nTextauszug:\n{self.text_to_explain}"

            if provider == "gemini" and api_key.strip():
                from google import genai
                client = genai.Client(api_key=api_key.strip())
                resp = client.models.generate_content(
                    model=model_name or "gemini-2.5-flash",
                    contents=f"{system_prompt}\n\n{user_prompt}"
                )
                self.finished_explanation.emit(resp.text.strip())
                return

            # Ollama
            import json
            import urllib.request
            url = "http://localhost:11434/api/generate"
            payload = {
                "model": model_name or "qwen2.5vl:latest",
                "prompt": f"<system>\n{system_prompt}\n</system>\n\n<user>\n{user_prompt}\n</user>",
                "stream": False,
                "options": {"temperature": 0.3, "num_ctx": 4096}
            }
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=90.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.finished_explanation.emit(data.get("response", "").strip())

        except Exception as e:
            self.error_occurred.emit(str(e))


class AcademicDictionaryWorker(QThread):
    finished_result = Signal(str, str)  # header, formatted_result_text
    error_occurred = Signal(str)

    def __init__(self, text: str, mode: str = "auto", parent=None):
        super().__init__(parent)
        self.text = normalize_academic_text(text)
        self.mode = mode

    def run(self):
        try:
            clean_text = self.text
            words = clean_text.split()
            if self.mode == "dictionary" or (len(words) <= 3 and self.mode != "translate"):
                res = lookup_dictionary(clean_text)
                term = res.get("term", clean_text)
                translations = res.get("translations", [])
                definitions = res.get("definitions", [])

                html_parts = [
                    f"<div style='margin-bottom: 12px;'>"
                    f"<div style='font-size: 14px; font-weight: bold; color: #58A6FF; margin-bottom: 8px;'>📖 Wörterbuch: &laquo;{term}&raquo;</div>"
                ]

                if translations:
                    html_parts.append("<div style='font-size: 11px; font-weight: bold; color: #8B949E; text-transform: uppercase; margin-bottom: 4px;'>Übersetzungen (Dict.cc)</div>")
                    html_parts.append("<div style='background-color: #162035; border: 1px solid #233554; border-radius: 6px; padding: 8px 12px; margin-bottom: 10px;'>")
                    for en, de in translations:
                        html_parts.append(f"<div style='margin-bottom: 4px;'><b style='color: #F0F6FC;'>{en}</b> <span style='color: #388BFD;'>➔</span> <span style='color: #7EE787;'>{de}</span></div>")
                    html_parts.append("</div>")

                if definitions:
                    html_parts.append("<div style='font-size: 11px; font-weight: bold; color: #8B949E; text-transform: uppercase; margin-bottom: 4px;'>Definitionen & Wortarten</div>")
                    html_parts.append("<div style='background-color: #162035; border: 1px solid #233554; border-radius: 6px; padding: 8px 12px; margin-bottom: 10px;'>")
                    for item in definitions:
                        pos = item[0]
                        d = item[1]
                        ex = item[2] if len(item) > 2 else ""
                        html_parts.append(f"<div style='margin-bottom: 6px;'><span style='background-color: #1F2E4D; color: #A5D6FF; padding: 1px 6px; border-radius: 4px; font-size: 10px;'>{pos}</span> <span style='color: #C9D1D9;'>{d}</span>")
                        if ex:
                            html_parts.append(f"<div style='color: #8B949E; font-style: italic; margin-left: 12px; font-size: 11px; margin-top: 2px;'>Beispiel: &bdquo;{ex}&ldquo;</div>")
                        html_parts.append("</div>")
                    html_parts.append("</div>")

                if not translations and not definitions:
                    tr, engine = translate_text(clean_text)
                    html_parts.append(f"<div style='font-size: 11px; font-weight: bold; color: #8B949E; text-transform: uppercase; margin-bottom: 4px;'>Übersetzung ({engine})</div>")
                    html_parts.append(f"<div style='background-color: #162035; border: 1px solid #233554; border-radius: 6px; padding: 8px 12px; color: #7EE787; font-weight: 500;'>{tr}</div>")

                html_parts.append("</div>")
                formatted = "".join(html_parts)
                self.finished_result.emit("Wörterbuch", formatted)
            else:
                # Multi-word sentence or paragraph translation
                tr, engine = translate_text(clean_text)
                formatted = (
                    f"<div style='font-family: -apple-system, BlinkMacSystemFont, Segoe UI, Roboto, Helvetica, Arial, sans-serif;'>"
                    f"  <div style='display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; padding-bottom: 6px; border-bottom: 1px solid #233554;'>"
                    f"    <span style='font-size: 12px; font-weight: bold; color: #58A6FF;'>🌐 Fachübersetzung</span>"
                    f"    <span style='font-size: 10px; color: #8B949E; background-color: #162035; border: 1px solid #233554; padding: 2px 6px; border-radius: 4px;'>{engine}</span>"
                    f"  </div>"
                    f"  <div style='margin-bottom: 10px;'>"
                    f"    <div style='font-size: 10px; font-weight: bold; color: #8B949E; text-transform: uppercase; margin-bottom: 4px; letter-spacing: 0.5px;'>Original</div>"
                    f"    <div style='background-color: #162035; border: 1px solid #233554; border-radius: 6px; padding: 8px 10px; color: #8B949E; font-style: italic; font-size: 11px; line-height: 1.4;'>"
                    f"      {clean_text}"
                    f"    </div>"
                    f"  </div>"
                    f"  <div>"
                    f"    <div style='font-size: 10px; font-weight: bold; color: #58A6FF; text-transform: uppercase; margin-bottom: 4px; letter-spacing: 0.5px;'>Deutsch</div>"
                    f"    <div style='background-color: #0E2238; border: 1px solid #1D4A7A; border-radius: 6px; padding: 10px 12px; color: #F0F6FC; font-size: 12px; line-height: 1.5; font-weight: 500;'>"
                    f"      {tr}"
                    f"    </div>"
                    f"  </div>"
                    f"</div>"
                )
                self.finished_result.emit("Übersetzung", formatted)
        except Exception as e:
            self.error_occurred.emit(str(e))


class PageThumbnailWorker(QThread):
    thumbnail_ready = Signal(int, bytes, int, int)  # page_idx, raw_samples, width, height

    def __init__(self, file_path: str, max_pages: Optional[int] = None, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.max_pages = max_pages
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        if not self.file_path or not os.path.exists(self.file_path):
            return
        try:
            import fitz
            doc = fitz.open(self.file_path)
            total = len(doc) if self.max_pages is None else min(len(doc), self.max_pages)
            for p_idx in range(total):
                if self._is_cancelled:
                    break
                try:
                    page = doc[p_idx]
                    # Targeted scale factor to directly generate ~90px wide thumbnail with zero resize overhead
                    w = page.rect.width
                    zoom = max(0.1, min(1.0, 90.0 / w)) if w > 0 else 0.2
                    mat = fitz.Matrix(zoom, zoom)
                    pix = page.get_pixmap(matrix=mat, alpha=False)
                    samples = bytes(pix.samples)
                    self.thumbnail_ready.emit(p_idx, samples, pix.width, pix.height)
                    # Yield CPU and permit GUI event processing headroom between rendered pages
                    self.msleep(15)
                except Exception:
                    continue
            doc.close()
        except Exception:
            pass


class PdfStreamLoaderWorker(QThread):
    """Asynchronous file reader & cloud-hydration worker so large or Google-Drive-streamed PDFs
    never freeze the UI or show a blank white window while loading.
    """
    progress_changed = Signal(int, float, float)  # percent, read_mb, total_mb
    file_ready = Signal(str)                      # resolved_file_path
    error_occurred = Signal(str)

    def __init__(self, file_path: str, book_id: str = "", parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.book_id = book_id
        self._is_cancelled = False

    def cancel(self) -> None:
        self._is_cancelled = True

    def run(self) -> None:
        import time
        try:
            path = self.file_path
            if path and not os.path.exists(path):
                path = resolve_and_heal_book_path(path, book_id=self.book_id)

            if self._is_cancelled:
                return

            if not path or not os.path.exists(path):
                self.error_occurred.emit(f"PDF-Datei nicht gefunden:\n{path or self.file_path}")
                return

            total_bytes = os.path.getsize(path)
            total_mb = max(0.1, total_bytes / (1024 * 1024))

            # Smart Fast-Start: If file is locally available, immediately initialize view!
            # For large files (> 60 MB), pre-reading hundreds of MBs sequentially can delay render by 15-20s.
            # QPdfDocument and OS memory mapping only require the initial header (first few MBs) to begin display!
            max_preload = min(total_bytes, 8 * 1024 * 1024)  # 8 MB fast hydration
            chunk_size = 512 * 1024  # 512 KB chunks
            read_bytes = 0

            if total_bytes > 0:
                with open(path, "rb") as f:
                    while not self._is_cancelled and read_bytes < max_preload:
                        buf = f.read(chunk_size)
                        if not buf or self._is_cancelled:
                            break
                        read_bytes += len(buf)
                        pct = min(98, int((read_bytes * 100) / max_preload))
                        read_mb = read_bytes / (1024 * 1024)
                        self.progress_changed.emit(pct, read_mb, total_mb)

            if not self._is_cancelled:
                self.progress_changed.emit(100, total_mb, total_mb)
                self.file_ready.emit(path)
        except Exception as e:
            if not self._is_cancelled:
                self.error_occurred.emit(f"Fehler beim Lesen der PDF-Datei:\n{str(e)}")


class TocLoaderWorker(QThread):
    finished_toc = Signal(list)

    def __init__(self, file_path: str, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        try:
            items = extract_pdf_toc(self.file_path) if self.file_path and os.path.exists(self.file_path) else []
        except Exception:
            items = []
        if not self._is_cancelled:
            self.finished_toc.emit(items)


# Module-level worker registry to prevent Python GC from destroying active QThreads before native run() finishes
_ACTIVE_READER_WORKERS = set()


def _retain_worker(worker: QThread) -> None:
    """Keeps a strong Python reference to a QThread until its native run() completes cleanly."""
    if worker is None:
        return
    _ACTIVE_READER_WORKERS.add(worker)
    worker.finished.connect(lambda: _ACTIVE_READER_WORKERS.discard(worker))


class FixedPillCapsule(QFrame):
    """Rigid layout pill frame that guarantees fixed geometry and prevents QBoxLayout squeezing."""
    def __init__(self, width: int, height: int, parent=None):
        super().__init__(parent)
        self.setFixedSize(width, height)

    def sizeHint(self) -> QSize:
        return QSize(self.width(), self.height())

    def minimumSizeHint(self) -> QSize:
        return QSize(self.width(), self.height())


class PdfReaderDialog(QDialog):
    """Integrated In-App PDF Reader with TOC Navigation, Auto-Saved Progress, Notes & AI Assistant."""

    progress_updated = Signal(str, int)  # book_id, current_page

    def __init__(self, book: Dict[str, Any], initial_page: int = 1, toc_items: Optional[List] = None, parent=None):
        super().__init__(parent)
        self.book = book
        self.book_id = str(book.get("id", ""))
        self.file_path = book.get("file_path", "")
        self.book_title = book.get("title", "Dokument")
        self.initial_page = max(1, int(initial_page))
        self._preloaded_toc = toc_items

        self.setWindowTitle(f"Campus-Reader • {self.book_title}")
        self.resize(1300, 880)
        self.setMinimumSize(1020, 680)
        self.setWindowFlags(
            Qt.Dialog | Qt.WindowTitleHint | Qt.WindowMaximizeButtonHint | Qt.WindowCloseButtonHint
        )

        self.setStyleSheet("""
            QDialog {
                background-color: #0B0F19;
                color: #F0F6FC;
            }
        """)

        # Turbo Fast-Start for very large books (> 250 pages or > 80 MB):
        # MultiPage forces QtPdf to pre-layout every single page immediately, blocking GUI for 15-20s.
        # SinglePage renders in < 1 second. Users can switch to MultiPage at any time via the toolbar button.
        book_pages = book.get("page_count", 0) or 0
        book_size = book.get("file_size", 0) or 0
        self._is_large_book = (book_pages > 250) or (book_size > 60 * 1024 * 1024)

        self.doc = QPdfDocument(self) if HAS_QT_PDF else None
        self.view = QPdfView(self) if HAS_QT_PDF else None
        self.search_model = QPdfSearchModel(self) if HAS_QT_PDF and QPdfSearchModel else None
        if self.view and self.search_model and self.doc:
            self.search_model.setDocument(self.doc)
            self.view.setSearchModel(self.search_model)
            self.search_model.countChanged.connect(self._on_search_count_changed)

        self._explainer_thread: Optional[AiExplainerWorker] = None
        self._toc_thread: Optional[TocLoaderWorker] = None
        self._thumb_thread: Optional[PageThumbnailWorker] = None
        self._stream_loader_thread: Optional[PdfStreamLoaderWorker] = None
        self._is_closing = False
        self._is_jumping = False
        self._hud_label: Optional[QLabel] = None
        self._hud_timer = QTimer(self)
        self._hud_timer.setSingleShot(True)
        self._hud_timer.timeout.connect(self._hide_page_hud)

        # Visual Theme / Filter Mode: "normal", "sepia", "dark"
        self._color_mode = "normal"
        self._color_effect: Optional[QGraphicsColorizeEffect] = None
        self._dim_overlay: Optional[QWidget] = None
        self._pan_start = None

        # Search index navigation state
        self._current_search_match_idx = -1
        self._total_search_matches = 0
        self._last_searched_query = ""

        # Performance & Selection state
        self._selection_overlay: Optional[PdfSelectionOverlay] = None
        self._thumbnails_loaded = False
        self._toc_page_offset: Optional[int] = None

        if not HAS_QT_PDF:
            # Fallback when QtPdf is not present in binary
            QMessageBox.information(
                self,
                "Integrierter Reader nicht verfügbar",
                "Das native QtPdf-Modul ist nicht verfügbar.\nDas Buch wird im Standard-PDF-Viewer (z.B. Edge) geöffnet.",
            )
            open_pdf_in_edge(self.file_path, page=self.initial_page)
            self.reject()
            return

        self._build_ui()
        self._setup_shortcuts()
        QTimer.singleShot(0, self._load_document)

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # -------------------------------------------------------------
        # 1. Top Control Bar (Harmonized Modern Dark SaaS Pill Design)
        # -------------------------------------------------------------
        top_bar = QFrame()
        top_bar.setFixedHeight(48)
        top_bar.setStyleSheet("""
            QFrame {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #111726, stop:1 #0B0F19);
                border-bottom: 1px solid #1E293B;
            }
        """)
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(12, 6, 12, 6)
        top_layout.setSpacing(6)

        # Toggle TOC Button (Left Sidebar Toggle)
        self.btn_toggle_toc = QPushButton("  Inhalt")
        self.btn_toggle_toc.setIcon(create_vector_icon("notes", "#58A6FF", 14))
        self.btn_toggle_toc.setCheckable(True)
        self.btn_toggle_toc.setChecked(True)
        self.btn_toggle_toc.setAutoDefault(False)
        self.btn_toggle_toc.setDefault(False)
        self.btn_toggle_toc.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_toc.setFixedHeight(32)
        self.btn_toggle_toc.setStyleSheet(self._button_style())
        self.btn_toggle_toc.clicked.connect(self._toggle_toc_panel)
        top_layout.addWidget(self.btn_toggle_toc)

        # Toggle Notes / AI Button (Right Sidebar Toggle)
        self.btn_toggle_notes = QPushButton("  Notizen & KI")
        self.btn_toggle_notes.setIcon(create_vector_icon("book", "#A371F7", 14))
        self.btn_toggle_notes.setCheckable(True)
        self.btn_toggle_notes.setChecked(False)
        self.btn_toggle_notes.setAutoDefault(False)
        self.btn_toggle_notes.setDefault(False)
        self.btn_toggle_notes.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_notes.setFixedHeight(32)
        self.btn_toggle_notes.setStyleSheet(self._button_style())
        self.btn_toggle_notes.clicked.connect(self._toggle_notes_panel)
        top_layout.addWidget(self.btn_toggle_notes)

        # Subtle Vertical Separator
        sep1 = QFrame()
        sep1.setFrameShape(QFrame.VLine)
        sep1.setStyleSheet("border: none; background-color: #1E293B; width: 1px;")
        sep1.setFixedHeight(24)
        top_layout.addWidget(sep1)

        # Page Navigation Pill Capsule: [ ‹ ] [ Page Input ] [ / Total ] [ › ]
        nav_capsule = FixedPillCapsule(180, 32)
        nav_capsule.setStyleSheet("""
            QFrame#NavCapsule {
                background-color: #111726;
                border: 1px solid #233148;
                border-radius: 6px;
            }
            QFrame#NavCapsule:hover {
                border-color: #388BFD;
            }
        """)
        nav_capsule.setObjectName("NavCapsule")
        nav_layout = QHBoxLayout(nav_capsule)
        nav_layout.setContentsMargins(6, 2, 6, 2)
        nav_layout.setSpacing(4)

        # Micro icon-button stylesheet to strictly override global QPushButton padding
        icon_btn_style = """
            QPushButton {
                background: transparent;
                color: #C9D1D9;
                border: none;
                border-radius: 4px;
                font-size: 15px;
                font-weight: bold;
                padding: 0px;
                margin: 0px;
            }
            QPushButton:hover {
                background-color: #1F2C44;
                color: #58A6FF;
            }
            QPushButton:pressed {
                background-color: #0F1624;
            }
        """

        # Square Icon Pill Button Stylesheet (32x32)
        square_icon_style = """
            QPushButton {
                background-color: #111726;
                color: #C9D1D9;
                border: 1px solid #233148;
                border-radius: 6px;
                font-size: 14px;
                padding: 0px;
                margin: 0px;
            }
            QPushButton:hover {
                background-color: #1A253D;
                border-color: #388BFD;
                color: #FFFFFF;
            }
            QPushButton:pressed {
                background-color: #0F1624;
            }
            QPushButton:checked {
                background-color: #1A2E4C;
                border-color: #58A6FF;
                color: #58A6FF;
            }
        """

        # Previous Page Button
        btn_prev = QPushButton("‹")
        btn_prev.setFixedSize(26, 26)
        btn_prev.setAutoDefault(False)
        btn_prev.setDefault(False)
        btn_prev.setCursor(Qt.PointingHandCursor)
        btn_prev.setToolTip("Vorherige Seite (←)")
        btn_prev.setStyleSheet(icon_btn_style)
        btn_prev.clicked.connect(self._prev_page)
        nav_layout.addWidget(btn_prev)

        # Clean Page Number LineEdit with clear visibility and generous width
        from PySide6.QtGui import QIntValidator
        self.spin_page = QLineEdit()
        self.spin_page.setValidator(QIntValidator(1, 99999, self))
        self.spin_page.setText(str(self.initial_page))
        self.spin_page.setFixedWidth(54)
        self.spin_page.setFixedHeight(24)
        self.spin_page.setAlignment(Qt.AlignCenter)
        self.spin_page.setToolTip("Direkt zu Seitenzahl springen (Zahl eingeben + Enter)")
        self.spin_page.setStyleSheet("""
            QLineEdit {
                background-color: #172033;
                color: #58A6FF;
                border: 1px solid #283955;
                border-radius: 4px;
                font-weight: 700;
                font-size: 12px;
                padding: 1px 3px;
                margin: 0px;
            }
            QLineEdit:focus {
                border-color: #58A6FF;
                background-color: #1D2A45;
                color: #FFFFFF;
            }
        """)
        self.spin_page.returnPressed.connect(self._on_page_input_submitted)
        nav_layout.addWidget(self.spin_page)

        # Total Pages Label
        self.lbl_total_pages = QLabel("/ 1")
        self.lbl_total_pages.setFont(QFont("Segoe UI", 9, QFont.Bold))
        self.lbl_total_pages.setStyleSheet("color: #798CA6; border: none; background: transparent; padding: 0 4px;")
        nav_layout.addWidget(self.lbl_total_pages)

        # Next Page Button
        btn_next = QPushButton("›")
        btn_next.setFixedSize(26, 26)
        btn_next.setAutoDefault(False)
        btn_next.setDefault(False)
        btn_next.setCursor(Qt.PointingHandCursor)
        btn_next.setToolTip("Nächste Seite (→)")
        btn_next.setStyleSheet(icon_btn_style)
        btn_next.clicked.connect(self._next_page)
        nav_layout.addWidget(btn_next)

        top_layout.addWidget(nav_capsule)

        # Subtle Vertical Separator
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.VLine)
        sep2.setStyleSheet("border: none; background-color: #1E293B; width: 1px;")
        sep2.setFixedHeight(24)
        top_layout.addWidget(sep2)

        # Zoom Controls Pill Capsule: [ − ] [ + ] [ Breite ]
        zoom_capsule = FixedPillCapsule(136, 32)
        zoom_capsule.setStyleSheet("""
            QFrame#ZoomCapsule {
                background-color: #111726;
                border: 1px solid #233148;
                border-radius: 6px;
            }
            QFrame#ZoomCapsule:hover {
                border-color: #388BFD;
            }
        """)
        zoom_capsule.setObjectName("ZoomCapsule")
        zoom_layout = QHBoxLayout(zoom_capsule)
        zoom_layout.setContentsMargins(4, 2, 4, 2)
        zoom_layout.setSpacing(3)

        btn_zoom_out = QPushButton("−")
        btn_zoom_out.setFixedSize(26, 26)
        btn_zoom_out.setAutoDefault(False)
        btn_zoom_out.setDefault(False)
        btn_zoom_out.setCursor(Qt.PointingHandCursor)
        btn_zoom_out.setToolTip("Verkleinern (Strg -)")
        btn_zoom_out.setStyleSheet(icon_btn_style)
        btn_zoom_out.clicked.connect(self._zoom_out)
        zoom_layout.addWidget(btn_zoom_out)

        btn_zoom_in = QPushButton("+")
        btn_zoom_in.setFixedSize(26, 26)
        btn_zoom_in.setAutoDefault(False)
        btn_zoom_in.setDefault(False)
        btn_zoom_in.setCursor(Qt.PointingHandCursor)
        btn_zoom_in.setToolTip("Vergrößern (Strg +)")
        btn_zoom_in.setStyleSheet(icon_btn_style)
        btn_zoom_in.clicked.connect(self._zoom_in)
        zoom_layout.addWidget(btn_zoom_in)

        # Micro divider inside zoom capsule
        zoom_sep = QFrame()
        zoom_sep.setFrameShape(QFrame.VLine)
        zoom_sep.setStyleSheet("border: none; background-color: #233148; width: 1px;")
        zoom_sep.setFixedHeight(18)
        zoom_layout.addWidget(zoom_sep)

        self.btn_fit_width = QPushButton("Breite")
        self.btn_fit_width.setToolTip("Dokument an Fensterbreite anpassen (Strg+0)")
        self.btn_fit_width.setAutoDefault(False)
        self.btn_fit_width.setDefault(False)
        self.btn_fit_width.setCursor(Qt.PointingHandCursor)
        self.btn_fit_width.setFixedHeight(24)
        self.btn_fit_width.setStyleSheet("""
            QPushButton {
                background: transparent;
                color: #C9D1D9;
                border: none;
                border-radius: 4px;
                padding: 0 6px;
                margin: 0px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #1F2C44;
                color: #58A6FF;
            }
            QPushButton:pressed {
                background-color: #0F1624;
            }
        """)
        self.btn_fit_width.clicked.connect(self._fit_width)
        zoom_layout.addWidget(self.btn_fit_width)

        top_layout.addWidget(zoom_capsule)

        # Page Mode Toggle: MultiPage vs SinglePage (Icon Pill)
        initial_page_icon = "📄" if self._is_large_book else "📜"
        initial_page_tip = "Modus: Einzelseite (klicken für fortlaufend)" if self._is_large_book else "Modus: Fortlaufend (klicken für Einzelseite)"
        self.btn_page_mode = QPushButton(initial_page_icon)
        self.btn_page_mode.setToolTip(f"{initial_page_tip} (Strg+M)")
        self.btn_page_mode.setAutoDefault(False)
        self.btn_page_mode.setDefault(False)
        self.btn_page_mode.setCursor(Qt.PointingHandCursor)
        self.btn_page_mode.setFixedSize(32, 32)
        self.btn_page_mode.setStyleSheet(square_icon_style)
        self.btn_page_mode.clicked.connect(self._toggle_page_mode)
        top_layout.addWidget(self.btn_page_mode)

        # Color Theme / Filter Mode Toggle (Icon Pill)
        self.btn_reading_theme = QPushButton("☀️")
        self.btn_reading_theme.setToolTip("Farbmodus wechseln (Normal / Sepia / Dunkel)")
        self.btn_reading_theme.setAutoDefault(False)
        self.btn_reading_theme.setDefault(False)
        self.btn_reading_theme.setCursor(Qt.PointingHandCursor)
        self.btn_reading_theme.setFixedSize(32, 32)
        self.btn_reading_theme.setStyleSheet(square_icon_style)
        self.btn_reading_theme.clicked.connect(self._cycle_reading_theme)
        top_layout.addWidget(self.btn_reading_theme)

        # Bookmark Toggle Button (Icon Pill)
        self.btn_bookmark = QPushButton("☆")
        self.btn_bookmark.setToolTip("Lesezeichen auf aktueller Seite setzen / entfernen (Strg+D)")
        self.btn_bookmark.setAutoDefault(False)
        self.btn_bookmark.setDefault(False)
        self.btn_bookmark.setCursor(Qt.PointingHandCursor)
        self.btn_bookmark.setFixedSize(32, 32)
        self.btn_bookmark.setStyleSheet(square_icon_style)
        self.btn_bookmark.clicked.connect(self._toggle_bookmark)
        top_layout.addWidget(self.btn_bookmark)

        # Copy Current Page Text Button (Icon Pill)
        self.btn_copy_text = QPushButton("📋")
        self.btn_copy_text.setToolTip("Gesamten Text der aktuellen Seite kopieren")
        self.btn_copy_text.setAutoDefault(False)
        self.btn_copy_text.setDefault(False)
        self.btn_copy_text.setCursor(Qt.PointingHandCursor)
        self.btn_copy_text.setFixedSize(32, 32)
        self.btn_copy_text.setStyleSheet(square_icon_style)
        self.btn_copy_text.clicked.connect(self._copy_page_text)
        top_layout.addWidget(self.btn_copy_text)

        # Search Toggle Button (Icon Pill)
        self.btn_search = QPushButton("🔍")
        self.btn_search.setToolTip("Volltextsuche einblenden (Strg+F)")
        self.btn_search.setCheckable(True)
        self.btn_search.setChecked(False)
        self.btn_search.setAutoDefault(False)
        self.btn_search.setDefault(False)
        self.btn_search.setCursor(Qt.PointingHandCursor)
        self.btn_search.setFixedSize(32, 32)
        self.btn_search.setStyleSheet(square_icon_style)
        self.btn_search.clicked.connect(self._toggle_search_bar)
        top_layout.addWidget(self.btn_search)

        top_layout.addStretch()

        # Fullscreen Toggle Button (Square Icon Pill)
        self.btn_minimize = QPushButton("—")
        self.btn_minimize.setToolTip("Reader in Tab-Leiste minimieren")
        self.btn_minimize.setAutoDefault(False)
        self.btn_minimize.setDefault(False)
        self.btn_minimize.setCursor(Qt.PointingHandCursor)
        self.btn_minimize.setFixedSize(32, 32)
        self.btn_minimize.setStyleSheet(square_icon_style)
        self.btn_minimize.clicked.connect(self.hide)
        top_layout.addWidget(self.btn_minimize)

        self.btn_fullscreen = QPushButton("⛶")
        self.btn_fullscreen.setToolTip("Vollbildmodus ein/ausschalten (F11)")
        self.btn_fullscreen.setAutoDefault(False)
        self.btn_fullscreen.setDefault(False)
        self.btn_fullscreen.setCursor(Qt.PointingHandCursor)
        self.btn_fullscreen.setFixedSize(32, 32)
        self.btn_fullscreen.setStyleSheet(square_icon_style)
        self.btn_fullscreen.clicked.connect(self._toggle_fullscreen)
        top_layout.addWidget(self.btn_fullscreen)

        # Open externally in Edge button
        btn_edge = QPushButton("  Edge")
        btn_edge.setIcon(create_vector_icon("research", "#58A6FF", 14))
        btn_edge.setToolTip("Dokument alternativ in Microsoft Edge öffnen (ideal für Stifte, Freihandmarkierungen & Notizen)")
        btn_edge.setAutoDefault(False)
        btn_edge.setDefault(False)
        btn_edge.setCursor(Qt.PointingHandCursor)
        btn_edge.setFixedHeight(32)
        btn_edge.setStyleSheet(self._button_style())
        btn_edge.clicked.connect(self._open_in_edge)
        top_layout.addWidget(btn_edge)

        # Close Reader Button (Square ruby pill)
        btn_close = QPushButton("✕")
        btn_close.setToolTip("Reader schließen (Esc)")
        btn_close.setAutoDefault(False)
        btn_close.setDefault(False)
        btn_close.setCursor(Qt.PointingHandCursor)
        btn_close.setFixedSize(32, 32)
        btn_close.setStyleSheet("""
            QPushButton {
                background-color: #211215;
                color: #FF7B72;
                border: 1px solid #482329;
                border-radius: 6px;
                font-size: 14px;
                font-weight: bold;
                padding: 0px;
                margin: 0px;
            }
            QPushButton:hover {
                background-color: #381920;
                border-color: #F85149;
                color: #FFA198;
            }
            QPushButton:pressed {
                background-color: #170B0D;
            }
        """)
        btn_close.clicked.connect(self.accept)
        top_layout.addWidget(btn_close)

        root_layout.addWidget(top_bar)

        # -------------------------------------------------------------
        # 1.5 Collapsible In-App Search Bar
        # -------------------------------------------------------------
        self.search_bar_frame = QFrame()
        self.search_bar_frame.setFixedHeight(44)
        self.search_bar_frame.setVisible(False)
        self.search_bar_frame.setStyleSheet("""
            QFrame {
                background-color: #121826;
                border-bottom: 1px solid #232F48;
            }
        """)
        search_lay = QHBoxLayout(self.search_bar_frame)
        search_lay.setContentsMargins(20, 6, 20, 6)
        search_lay.setSpacing(8)

        lbl_s_icon = QLabel("🔍")
        lbl_s_icon.setStyleSheet("color: #58A6FF; font-size: 13px; background: transparent; border: none;")
        search_lay.addWidget(lbl_s_icon)

        self.input_search = QLineEdit()
        self.input_search.setPlaceholderText("Text im Dokument suchen...")
        self.input_search.setFixedWidth(280)
        self.input_search.setFixedHeight(28)
        self.input_search.setStyleSheet("""
            QLineEdit {
                background-color: #1A2234;
                color: #FFFFFF;
                border: 1px solid #2D3D5D;
                border-radius: 4px;
                padding: 2px 8px;
                font-size: 12px;
            }
            QLineEdit:focus {
                border-color: #58A6FF;
            }
        """)
        self.input_search.textChanged.connect(self._on_search_query_changed)
        self.input_search.returnPressed.connect(self._on_search_return_pressed)
        search_lay.addWidget(self.input_search)

        self.btn_search_prev = QPushButton("◀ Vorheriger")
        self.btn_search_prev.setAutoDefault(False)
        self.btn_search_prev.setDefault(False)
        self.btn_search_prev.setFixedHeight(28)
        self.btn_search_prev.setCursor(Qt.PointingHandCursor)
        self.btn_search_prev.setStyleSheet(self._button_style())
        self.btn_search_prev.clicked.connect(self._search_prev)
        search_lay.addWidget(self.btn_search_prev)

        self.btn_search_next = QPushButton("Nächster ▶")
        self.btn_search_next.setAutoDefault(False)
        self.btn_search_next.setDefault(False)
        self.btn_search_next.setFixedHeight(28)
        self.btn_search_next.setCursor(Qt.PointingHandCursor)
        self.btn_search_next.setStyleSheet(self._button_style())
        self.btn_search_next.clicked.connect(self._search_next)
        search_lay.addWidget(self.btn_search_next)

        self.lbl_search_count = QLabel("")
        self.lbl_search_count.setStyleSheet("color: #8B949E; font-size: 11px; font-weight: bold; background: transparent; border: none; padding-left: 8px;")
        search_lay.addWidget(self.lbl_search_count)

        search_lay.addStretch()

        btn_close_search = QPushButton("✕")
        btn_close_search.setAutoDefault(False)
        btn_close_search.setDefault(False)
        btn_close_search.setFixedSize(24, 24)
        btn_close_search.setCursor(Qt.PointingHandCursor)
        btn_close_search.setStyleSheet("color: #8B949E; background: transparent; border: none; font-size: 14px; font-weight: bold;")
        btn_close_search.clicked.connect(lambda: self._toggle_search_bar(False))
        search_lay.addWidget(btn_close_search)

        root_layout.addWidget(self.search_bar_frame)

        # -------------------------------------------------------------
        # 2. Central Splitter Area: [TOC] | [QPdfView] | [Notes & AI]
        # -------------------------------------------------------------
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setStyleSheet("""
            QSplitter::handle {
                background-color: #162035;
                width: 2px;
            }
        """)

        # Left: TOC Panel
        self.toc_panel = self._build_toc_panel()
        self.splitter.addWidget(self.toc_panel)

        # Center: QStackedWidget [0: Cyber-Obsidian Loading Screen, 1: QPdfView]
        self.center_stack = QStackedWidget()
        self.center_stack.setStyleSheet("background-color: #0E131F; border: none;")

        self.loading_panel = self._build_loading_panel()
        self.center_stack.addWidget(self.loading_panel)

        self.view.setDocument(self.doc)
        self.view.setFocusPolicy(Qt.StrongFocus)
        initial_page_mode = QPdfView.PageMode.SinglePage if self._is_large_book else QPdfView.PageMode.MultiPage
        self.view.setPageMode(initial_page_mode)
        self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self.view.setStyleSheet("""
            QPdfView {
                background-color: #0E131F;
                border: none;
            }
        """)

        # Overlay for mouse text selection
        vp = self.view.viewport()
        if vp:
            vp.setStyleSheet("background-color: #0E131F;")
            self._selection_overlay = PdfSelectionOverlay(vp)
            self._selection_overlay.setGeometry(vp.rect())
            self._selection_overlay.show()
            vp.installEventFilter(self)

        self.center_stack.addWidget(self.view)
        self.center_stack.setCurrentIndex(0)
        self.splitter.addWidget(self.center_stack)

        # Right: Notes & AI Explainer Panel
        self.notes_panel = self._build_notes_panel()
        self.notes_panel.setVisible(False)
        self.splitter.addWidget(self.notes_panel)

        # Initial Splitter ratios: 260px TOC, Main viewer, 320px Notes
        self.splitter.setSizes([260, 800, 320])
        root_layout.addWidget(self.splitter, stretch=1)

        # Connect QPdfView navigator signal
        nav = self.view.pageNavigator()
        nav.currentPageChanged.connect(self._on_pdf_page_changed)

    def _build_loading_panel(self) -> QWidget:
        """Creates a sleek Cyber-Obsidian loading overlay with progress bar and live MB status."""
        container = QFrame()
        container.setStyleSheet("background-color: #0E131F; border: none;")
        outer_lay = QVBoxLayout(container)
        outer_lay.setContentsMargins(24, 24, 24, 24)
        outer_lay.setAlignment(Qt.AlignCenter)

        card = QFrame()
        card.setFixedWidth(440)
        card.setStyleSheet("""
            QFrame {
                background-color: #131B2E;
                border: 1px solid #263656;
                border-radius: 16px;
            }
        """)
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(32, 28, 32, 28)
        card_lay.setSpacing(14)

        # Icon badge
        icon_lbl = QLabel()
        icon_lbl.setAlignment(Qt.AlignCenter)
        icon_lbl.setPixmap(create_vector_pixmap("book", "#58A6FF", 38))
        icon_lbl.setStyleSheet("background: transparent; border: none;")
        card_lay.addWidget(icon_lbl)

        # Book title
        title_lbl = QLabel(self.book_title)
        title_lbl.setAlignment(Qt.AlignCenter)
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet("""
            color: #F0F6FC;
            font-size: 16px;
            font-weight: 800;
            background: transparent;
            border: none;
        """)
        card_lay.addWidget(title_lbl)

        # Status text
        self.lbl_loading_status = QLabel("PDF-Dokument wird geladen…")
        self.lbl_loading_status.setAlignment(Qt.AlignCenter)
        self.lbl_loading_status.setStyleSheet("""
            color: #8B949E;
            font-size: 12px;
            font-weight: 600;
            background: transparent;
            border: none;
        """)
        card_lay.addWidget(self.lbl_loading_status)

        # Progress bar
        self.loading_bar = QProgressBar()
        self.loading_bar.setRange(0, 100)
        self.loading_bar.setValue(8)
        self.loading_bar.setTextVisible(True)
        self.loading_bar.setFormat("%p%")
        self.loading_bar.setFixedHeight(20)
        self.loading_bar.setStyleSheet("""
            QProgressBar {
                background-color: #0B0F19;
                border: 1px solid #1E293B;
                border-radius: 10px;
                color: #F0F6FC;
                font-size: 11px;
                font-weight: 700;
                text-align: center;
            }
            QProgressBar::chunk {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1F6FEB, stop:1 #58A6FF);
                border-radius: 9px;
            }
        """)
        card_lay.addWidget(self.loading_bar)

        hint_lbl = QLabel("Große Fachbücher oder Cloud-Dateien (Google Drive) werden flüssig zwischengespeichert.")
        hint_lbl.setAlignment(Qt.AlignCenter)
        hint_lbl.setWordWrap(True)
        hint_lbl.setStyleSheet("""
            color: #6E7681;
            font-size: 11px;
            background: transparent;
            border: none;
            padding-top: 2px;
        """)
        card_lay.addWidget(hint_lbl)

        btn_cancel_load = QPushButton("✕  Ladevorgang abbrechen & schließen (Esc)")
        btn_cancel_load.setCursor(Qt.PointingHandCursor)
        btn_cancel_load.setFixedHeight(32)
        btn_cancel_load.setStyleSheet("""
            QPushButton {
                background-color: #1C1417;
                color: #FF7B72;
                border: 1px solid #482329;
                border-radius: 8px;
                padding: 0 16px;
                font-size: 11px;
                font-weight: 700;
                margin-top: 4px;
            }
            QPushButton:hover {
                background-color: #381920;
                border-color: #F85149;
                color: #FFA198;
            }
        """)
        btn_cancel_load.clicked.connect(self.reject)
        card_lay.addWidget(btn_cancel_load, alignment=Qt.AlignCenter)

        outer_lay.addWidget(card, alignment=Qt.AlignCenter)
        return container

    def _build_toc_panel(self) -> QWidget:
        panel = QFrame()
        panel.setStyleSheet("""
            QFrame {
                background-color: #0D111A;
                border-right: 1px solid #1E283D;
            }
        """)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 8, 6, 8)
        layout.setSpacing(6)

        # Tab widget for TOC, Bookmarks, and Thumbnails
        self.sidebar_tabs = QTabWidget()
        self.sidebar_tabs.setStyleSheet("""
            QTabWidget::pane {
                border: none;
                background: transparent;
            }
            QTabBar::tab {
                background: #141C2E;
                color: #8B949E;
                border: 1px solid #1E283D;
                border-bottom: none;
                padding: 6px 10px;
                font-size: 11px;
                font-weight: 600;
                border-top-left-radius: 4px;
                border-top-right-radius: 4px;
                margin-right: 2px;
            }
            QTabBar::tab:selected {
                background: #1F2D4A;
                color: #58A6FF;
                border-color: #388BFD;
            }
            QTabBar::tab:hover:!selected {
                background: #182236;
                color: #C9D1D9;
            }
        """)

        # ---------------- Tab 1: Inhaltsverzeichnis (TOC) ----------------
        tab_toc = QWidget()
        lay_toc = QVBoxLayout(tab_toc)
        lay_toc.setContentsMargins(4, 6, 4, 4)
        lay_toc.setSpacing(6)

        self.tree_toc = QTreeWidget()
        self.tree_toc.setFocusPolicy(Qt.NoFocus)
        self.tree_toc.setSelectionMode(QTreeWidget.NoSelection)
        self.tree_toc.setItemDelegate(NoFocusItemDelegate(self.tree_toc))
        self.tree_toc.setHeaderHidden(True)
        self.tree_toc.setAnimated(True)
        self.tree_toc.setIndentation(14)
        self.tree_toc.setStyleSheet("""
            QTreeWidget {
                background-color: transparent;
                color: #C9D1D9;
                border: none;
                outline: none;
                font-size: 12px;
            }
            QTreeWidget::item {
                padding: 5px 6px;
                border-radius: 5px;
                margin-bottom: 2px;
            }
            QTreeWidget::item:hover {
                background-color: #162035;
                color: #FFFFFF;
            }
            QTreeWidget::item:selected {
                background-color: #1F365D;
                color: #58A6FF;
                font-weight: 600;
            }
            QScrollBar:vertical {
                border: none;
                background: transparent;
                width: 6px;
                margin: 0px;
            }
            QScrollBar::handle:vertical {
                background: #232F48;
                min-height: 20px;
                border-radius: 3px;
            }
            QScrollBar::handle:vertical:hover {
                background: #388BFD;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
        """)
        self.tree_toc.itemClicked.connect(self._on_toc_item_clicked)
        lay_toc.addWidget(self.tree_toc)
        self.sidebar_tabs.addTab(tab_toc, "📑 Inhalt")

        # ---------------- Tab 2: Lesezeichen (Bookmarks) ----------------
        tab_bm = QWidget()
        lay_bm = QVBoxLayout(tab_bm)
        lay_bm.setContentsMargins(4, 6, 4, 4)
        lay_bm.setSpacing(6)

        self.list_bookmarks = QListWidget()
        self.list_bookmarks.setFocusPolicy(Qt.NoFocus)
        self.list_bookmarks.setStyleSheet("""
            QListWidget {
                background-color: transparent;
                color: #C9D1D9;
                border: none;
                outline: none;
                font-size: 12px;
            }
            QListWidget::item {
                padding: 8px 10px;
                border-radius: 6px;
                margin-bottom: 4px;
                background-color: #141C2E;
                border: 1px solid #1E283D;
            }
            QListWidget::item:hover {
                background-color: #1F2D4A;
                border-color: #388BFD;
                color: #FFFFFF;
            }
            QListWidget::item:selected {
                background-color: #233658;
                border-color: #58A6FF;
                color: #58A6FF;
            }
        """)
        self.list_bookmarks.itemClicked.connect(self._on_bookmark_item_clicked)
        lay_bm.addWidget(self.list_bookmarks)
        self.sidebar_tabs.addTab(tab_bm, "⭐ Lesezeichen")

        # ---------------- Tab 3: Seiten-Vorschau (Thumbnails) ----------------
        tab_thumbs = QWidget()
        lay_thumbs = QVBoxLayout(tab_thumbs)
        lay_thumbs.setContentsMargins(4, 6, 4, 4)
        lay_thumbs.setSpacing(6)

        self.list_thumbnails = QListWidget()
        self.list_thumbnails.setFocusPolicy(Qt.NoFocus)
        self.list_thumbnails.setViewMode(QListWidget.IconMode)
        self.list_thumbnails.setIconSize(QSize(90, 120))
        self.list_thumbnails.setGridSize(QSize(110, 150))
        self.list_thumbnails.setMovement(QListWidget.Static)
        self.list_thumbnails.setResizeMode(QListWidget.Adjust)
        self.list_thumbnails.setStyleSheet("""
            QListWidget {
                background-color: transparent;
                color: #8B949E;
                border: none;
                outline: none;
                font-size: 11px;
            }
            QListWidget::item {
                padding: 4px;
                border-radius: 6px;
                border: 1px solid transparent;
            }
            QListWidget::item:hover {
                background-color: #162035;
                border-color: #388BFD;
                color: #FFFFFF;
            }
            QListWidget::item:selected {
                background-color: #1F365D;
                border-color: #58A6FF;
                color: #58A6FF;
                font-weight: bold;
            }
        """)
        self.list_thumbnails.itemClicked.connect(self._on_thumbnail_item_clicked)
        lay_thumbs.addWidget(self.list_thumbnails)
        self.sidebar_tabs.addTab(tab_thumbs, "🖼️ Vorschau")
        self.sidebar_tabs.currentChanged.connect(self._on_sidebar_tab_changed)
        layout.addWidget(self.sidebar_tabs, stretch=1)
        return panel

    def _build_notes_panel(self) -> QWidget:
        panel = QFrame()
        panel.setStyleSheet("""
            QFrame {
                background-color: #0D111A;
                border-left: 1px solid #1E283D;
            }
        """)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        # Header with Assistant & Notes tools
        lbl_hdr = QLabel("WÖRTERBUCH, ÜBERSETZER & NOTIZEN")
        lbl_hdr.setFont(QFont("Segoe UI", 8, QFont.Bold))
        lbl_hdr.setStyleSheet("color: #58A6FF; letter-spacing: 0.5px; border: none; background: transparent;")
        layout.addWidget(lbl_hdr)

        # Quick Assistant Action Buttons Row 1: Dictionary & Translator
        trans_btn_row = QHBoxLayout()
        btn_trans = QPushButton("🌐 Übersetzen")
        btn_trans.setAutoDefault(False)
        btn_trans.setDefault(False)
        btn_trans.setCursor(Qt.PointingHandCursor)
        btn_trans.setStyleSheet("""
            QPushButton {
                background-color: #11223A;
                color: #58A6FF;
                border: 1px solid #1F4275;
                border-radius: 4px;
                padding: 5px 8px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #173258;
                border-color: #58A6FF;
            }
        """)
        btn_trans.clicked.connect(lambda: self._trigger_dictionary_or_translate("translate"))
        trans_btn_row.addWidget(btn_trans)

        btn_dict = QPushButton("📖 Wörterbuch")
        btn_dict.setAutoDefault(False)
        btn_dict.setDefault(False)
        btn_dict.setCursor(Qt.PointingHandCursor)
        btn_dict.setStyleSheet("""
            QPushButton {
                background-color: #1A2822;
                color: #56D364;
                border: 1px solid #234E35;
                border-radius: 4px;
                padding: 5px 8px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #223B2F;
                border-color: #56D364;
            }
        """)
        btn_dict.clicked.connect(lambda: self._trigger_dictionary_or_translate("dictionary"))
        trans_btn_row.addWidget(btn_dict)
        layout.addLayout(trans_btn_row)

        # Quick Action Buttons Row 2: AI Explainer (removed per user request)
        ai_btn_row = QHBoxLayout()

        btn_sum = QPushButton("📑 Seite fassen")
        btn_sum.setAutoDefault(False)
        btn_sum.setDefault(False)
        btn_sum.setCursor(Qt.PointingHandCursor)
        btn_sum.setStyleSheet("""
            QPushButton {
                background-color: #162035;
                color: #79C0FF;
                border: 1px solid #283C64;
                border-radius: 4px;
                padding: 5px 8px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #1F2D4A;
                border-color: #58A6FF;
            }
        """)
        btn_sum.clicked.connect(lambda: self._ask_ai("summarize"))
        ai_btn_row.addWidget(btn_sum)
        layout.addLayout(ai_btn_row)

        # AI Response Area
        self.txt_ai_response = QTextEdit()
        self.txt_ai_response.setReadOnly(True)
        self.txt_ai_response.setPlaceholderText("Markiere einen Text oder klicke auf 'Begriff erklären' / 'Seite fassen' für eine KI-Zusammenfassung.")
        self.txt_ai_response.setStyleSheet("""
            QTextEdit {
                background-color: #121826;
                color: #F0F6FC;
                border: 1px solid #232F48;
                border-radius: 6px;
                padding: 10px;
                font-size: 12px;
                line-height: 1.5;
            }
        """)
        layout.addWidget(self.txt_ai_response, stretch=1)

        # Book Notes List
        lbl_notes_title = QLabel("EIGENE NOTIZEN ZU DIESEM BUCH")
        lbl_notes_title.setFont(QFont("Segoe UI", 8, QFont.Bold))
        lbl_notes_title.setStyleSheet("color: #8B949E; letter-spacing: 0.5px; margin-top: 6px; border: none; background: transparent;")
        layout.addWidget(lbl_notes_title)

        self.scroll_notes = QScrollArea()
        self.scroll_notes.setWidgetResizable(True)
        self.scroll_notes.setStyleSheet("background: transparent; border: none;")
        self.notes_container = QWidget()
        self.notes_layout = QVBoxLayout(self.notes_container)
        self.notes_layout.setContentsMargins(0, 0, 0, 0)
        self.notes_layout.setSpacing(6)
        self.scroll_notes.setWidget(self.notes_container)
        layout.addWidget(self.scroll_notes, stretch=1)

        # Add new note input box
        add_box = QHBoxLayout()
        self.input_new_note = QLineEdit()
        self.input_new_note.setPlaceholderText("Notiz zur aktuellen Seite erfassen...")
        self.input_new_note.setStyleSheet("""
            QLineEdit {
                background-color: #141C2E;
                color: #FFFFFF;
                border: 1px solid #232F48;
                border-radius: 4px;
                padding: 5px 8px;
                font-size: 11px;
            }
        """)
        self.input_new_note.returnPressed.connect(self._add_current_page_note)
        add_box.addWidget(self.input_new_note, stretch=1)

        btn_save_note = QPushButton("Speichern")
        btn_save_note.setCursor(Qt.PointingHandCursor)
        btn_save_note.setStyleSheet("""
            QPushButton {
                background-color: #1F6FEB;
                color: #FFFFFF;
                border: 1px solid #388BFD;
                border-radius: 4px;
                padding: 5px 10px;
                font-size: 11px;
                font-weight: 600;
            }
        """)
        btn_save_note.clicked.connect(self._add_current_page_note)
        add_box.addWidget(btn_save_note)
        layout.addLayout(add_box)

        self._refresh_notes_list()
        return panel

    def _button_style(self) -> str:
        return """
            QPushButton {
                background-color: #111726;
                color: #C9D1D9;
                border: 1px solid #233148;
                border-radius: 6px;
                padding: 4px 8px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #1A253D;
                border-color: #388BFD;
                color: #FFFFFF;
            }
            QPushButton:pressed {
                background-color: #0F1624;
            }
            QPushButton:checked {
                background-color: #1A2E4C;
                border-color: #58A6FF;
                color: #58A6FF;
            }
        """

    def _load_document(self) -> None:
        self.center_stack.setCurrentIndex(0)
        self.loading_bar.setValue(8)
        self.lbl_loading_status.setText("PDF-Dokument wird vorbereitet…")

        if self._stream_loader_thread and self._stream_loader_thread.isRunning():
            self._stream_loader_thread.cancel()
            try:
                self._stream_loader_thread.progress_changed.disconnect()
                self._stream_loader_thread.file_ready.disconnect()
                self._stream_loader_thread.error_occurred.disconnect()
            except Exception:
                pass

        # Use parent=None so thread can finish a blocked OS read in the background if dialog is closed mid-load
        self._stream_loader_thread = PdfStreamLoaderWorker(self.file_path, book_id=self.book_id, parent=None)
        _retain_worker(self._stream_loader_thread)
        self._stream_loader_thread.progress_changed.connect(self._on_stream_load_progress)
        self._stream_loader_thread.file_ready.connect(self._on_stream_file_ready)
        self._stream_loader_thread.error_occurred.connect(self._on_stream_load_error)
        self._stream_loader_thread.finished.connect(self._stream_loader_thread.deleteLater)
        self._stream_loader_thread.start()

    def _on_stream_load_progress(self, pct: int, read_mb: float, total_mb: float) -> None:
        if self._is_closing or not self.isVisible():
            return
        self.loading_bar.setValue(max(8, pct))
        self.lbl_loading_status.setText(f"Lade Buchdaten… {read_mb:.1f} / {total_mb:.1f} MB ({pct}%)")

    def _on_stream_load_error(self, err_msg: str) -> None:
        if self._is_closing or not self.isVisible():
            return
        self.lbl_loading_status.setText("Fehler beim Laden der PDF-Datei.")
        QMessageBox.critical(self, "Fehler", err_msg)

    def _on_stream_file_ready(self, resolved_path: str) -> None:
        if self._is_closing or not self.isVisible():
            return
        self.file_path = resolved_path
        self.book["file_path"] = resolved_path
        self.loading_bar.setValue(100)
        self.lbl_loading_status.setText("Seitenansicht wird initialisiert…")

        if not self.doc or self._is_closing:
            return

        self.doc.load(self.file_path)
        p_count = max(1, self.doc.pageCount())
        self.lbl_total_pages.setText(f"/ {p_count}")

        # Jump to initial page immediately for instant first-frame render
        target_idx = max(0, min(self.initial_page - 1, p_count - 1))
        self._update_page_input(target_idx + 1)
        self.view.pageNavigator().jump(target_idx, QPointF(0, 0), self.view.pageNavigator().currentZoom())

        self.center_stack.setCurrentIndex(1)
        self.view.setFocus()

        # Run initial setups safely
        self._record_progress(target_idx + 1)
        self._populate_toc()
        self._refresh_bookmarks_list()
        self._update_bookmark_button_state(self.initial_page)

    def _on_sidebar_tab_changed(self, index: int) -> None:
        # Tab 2 is "🖼️ Vorschau" (Thumbnails)
        if index == 2 and not self._thumbnails_loaded:
            self._thumbnails_loaded = True
            self._start_thumbnail_generation()

    def _start_thumbnail_generation(self) -> None:
        if not self.file_path or not os.path.exists(self.file_path):
            return
        if self._thumb_thread and self._thumb_thread.isRunning():
            self._thumb_thread.cancel()
            self._thumb_thread.wait(200)

        self.list_thumbnails.clear()
        self._thumb_thread = PageThumbnailWorker(self.file_path, max_pages=120, parent=None)
        _retain_worker(self._thumb_thread)
        self._thumb_thread.thumbnail_ready.connect(self._on_thumbnail_ready)
        self._thumb_thread.finished.connect(self._thumb_thread.deleteLater)
        self._thumb_thread.start()

    def _on_thumbnail_ready(self, page_idx: int, raw_samples: bytes, width: int, height: int) -> None:
        if self._is_closing:
            return
        from PySide6.QtGui import QImage, QPixmap, QIcon
        try:
            qimg = QImage(raw_samples, width, height, width * 3, QImage.Format.Format_RGB888)
            pixmap = QPixmap.fromImage(qimg)
            item = QListWidgetItem(QIcon(pixmap), f"S. {page_idx + 1}")
            item.setData(Qt.UserRole, page_idx + 1)
            item.setTextAlignment(Qt.AlignCenter)
            self.list_thumbnails.addItem(item)
        except Exception:
            pass

    def _on_thumbnail_item_clicked(self, item: QListWidgetItem) -> None:
        p_num = item.data(Qt.UserRole)
        if p_num:
            self._jump_to_page(int(p_num))
            self.view.setFocus()

    def _refresh_bookmarks_list(self) -> None:
        self.list_bookmarks.clear()
        if not self.book_id:
            return
        bms = get_book_bookmarks(self.book_id)
        if not bms:
            empty_item = QListWidgetItem("Noch keine Lesezeichen gesetzt.\n(Klicke oben auf '☆ Lesezeichen' oder drücke Strg+D)")
            empty_item.setFlags(Qt.NoItemFlags)
            self.list_bookmarks.addItem(empty_item)
            return

        for bm in bms:
            p = bm.get("page_number", 1)
            title = bm.get("title") or f"Lesezeichen auf Seite {p}"
            tag = bm.get("tag", "Wichtig")
            item = QListWidgetItem(f"⭐ Seite {p} • {title} [{tag}]")
            item.setData(Qt.UserRole, p)
            self.list_bookmarks.addItem(item)

    def _on_bookmark_item_clicked(self, item: QListWidgetItem) -> None:
        p_num = item.data(Qt.UserRole)
        if p_num:
            self._jump_to_page(int(p_num))
            self.view.setFocus()

    def _toggle_bookmark(self) -> None:
        curr_p = self.view.pageNavigator().currentPage() + 1
        now_bookmarked = toggle_book_bookmark(self.book_id, curr_p, title=f"S. {curr_p} im Buch", tag="Wichtig")
        self._update_bookmark_button_state(curr_p)
        self._refresh_bookmarks_list()

    def _update_bookmark_button_state(self, page_num: int) -> None:
        is_bm = is_page_bookmarked(self.book_id, page_num)
        if is_bm:
            self.btn_bookmark.setText("★")
            self.btn_bookmark.setToolTip("Lesezeichen auf dieser Seite entfernen (Strg+D)")
            self.btn_bookmark.setStyleSheet("""
                QPushButton {
                    background-color: #382A10;
                    color: #F2CC60;
                    border: 1px solid #D29922;
                    border-radius: 6px;
                    font-size: 14px;
                    font-weight: bold;
                    padding: 0px;
                    margin: 0px;
                }
                QPushButton:hover {
                    background-color: #4A3716;
                    border-color: #E3B341;
                    color: #FFF2B2;
                }
            """)
        else:
            self.btn_bookmark.setText("☆")
            self.btn_bookmark.setToolTip("Lesezeichen auf dieser Seite setzen (Strg+D)")
            self.btn_bookmark.setStyleSheet("""
                QPushButton {
                    background-color: #111726;
                    color: #C9D1D9;
                    border: 1px solid #233148;
                    border-radius: 6px;
                    font-size: 14px;
                    padding: 0px;
                    margin: 0px;
                }
                QPushButton:hover {
                    background-color: #1A253D;
                    border-color: #388BFD;
                    color: #FFFFFF;
                }
            """)

    def _cycle_reading_theme(self) -> None:
        modes = ["normal", "sepia", "dark"]
        curr_idx = modes.index(self._color_mode) if self._color_mode in modes else 0
        next_mode = modes[(curr_idx + 1) % len(modes)]
        self._set_reading_theme(next_mode)

    def _set_reading_theme(self, mode: str) -> None:
        self._color_mode = mode
        vp = self.view.viewport() if self.view else None
        if not vp:
            return

        if mode == "normal":
            vp.setGraphicsEffect(None)
            if self._dim_overlay:
                self._dim_overlay.hide()
            self.btn_reading_theme.setText("☀️")
            self.btn_reading_theme.setToolTip("Farbmodus: Normal (klicken für Sepia)")
            self.btn_reading_theme.setStyleSheet("""
                QPushButton {
                    background-color: #111726;
                    color: #C9D1D9;
                    border: 1px solid #233148;
                    border-radius: 6px;
                    font-size: 14px;
                    padding: 0px;
                    margin: 0px;
                }
                QPushButton:hover {
                    background-color: #1A253D;
                    border-color: #388BFD;
                    color: #FFFFFF;
                }
            """)
        elif mode == "sepia":
            if self._dim_overlay:
                self._dim_overlay.hide()
            effect = QGraphicsColorizeEffect(self)
            effect.setColor(QColor("#E8D8B8"))
            effect.setStrength(0.48)
            vp.setGraphicsEffect(effect)
            self.btn_reading_theme.setText("📜")
            self.btn_reading_theme.setToolTip("Farbmodus: Sepia (klicken für Dunkel)")
            self.btn_reading_theme.setStyleSheet("""
                QPushButton {
                    background-color: #2F2618;
                    color: #F8E3B6;
                    border: 1px solid #D4A359;
                    border-radius: 6px;
                    font-size: 14px;
                    padding: 0px;
                    margin: 0px;
                }
                QPushButton:hover {
                    background-color: #3F3320;
                    border-color: #E8B96C;
                }
            """)
        elif mode == "dark":
            vp.setGraphicsEffect(None)
            if not self._dim_overlay:
                self._dim_overlay = QWidget(vp)
                self._dim_overlay.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                self._dim_overlay.setStyleSheet("background-color: rgba(12, 16, 24, 130);")
            self._dim_overlay.setGeometry(vp.rect())
            self._dim_overlay.show()
            self._dim_overlay.raise_()
            self.btn_reading_theme.setText("🌙")
            self.btn_reading_theme.setToolTip("Farbmodus: Dunkel (klicken für Normal)")
            self.btn_reading_theme.setStyleSheet("""
                QPushButton {
                    background-color: #1A1F2C;
                    color: #8B949E;
                    border: 1px solid #388BFD;
                    border-radius: 6px;
                    font-size: 14px;
                    padding: 0px;
                    margin: 0px;
                }
                QPushButton:hover {
                    background-color: #232B3E;
                    border-color: #58A6FF;
                    color: #FFFFFF;
                }
            """)

    def _toggle_page_mode(self) -> None:
        if not self.view or not self.doc:
            return
        curr_p = max(1, self.view.pageNavigator().currentPage() + 1)
        if hasattr(self, "spin_page") and self.spin_page.text().isdigit():
            curr_p = max(1, int(self.spin_page.text()))
        self.view.setUpdatesEnabled(False)
        try:
            if self.view.pageMode() == QPdfView.PageMode.MultiPage:
                self.view.setPageMode(QPdfView.PageMode.SinglePage)
                self.btn_page_mode.setText("📄")
                self.btn_page_mode.setToolTip("Modus: Einzelseite (klicken für fortlaufend)")
            else:
                self.view.setPageMode(QPdfView.PageMode.MultiPage)
                self.btn_page_mode.setText("📜")
                self.btn_page_mode.setToolTip("Modus: Fortlaufend (klicken für Einzelseite)")

            target_idx = curr_p - 1
            zoom = self.view.pageNavigator().currentZoom()
            self.view.pageNavigator().jump(target_idx, QPointF(0, 0), zoom)
            self._update_page_input(curr_p)
            self._sync_active_thumbnail(target_idx)
        finally:
            self.view.setUpdatesEnabled(True)
        # Force QtPdf to actually scroll after MultiPage/SinglePage reflow by jumping via dummy page
        vsb = self.view.verticalScrollBar()
        def _force_jump(p=curr_p):
            if not self.view or not self.doc:
                return
            t_idx = max(0, min(p - 1, self.doc.pageCount() - 1))
            z = self.view.pageNavigator().currentZoom()
            if t_idx > 0:
                self.view.pageNavigator().jump(0, QPointF(0, 0), z)
            self.view.pageNavigator().jump(t_idx, QPointF(0, 0), z)
            self._update_page_input(p)

        def _on_range_ready(_min, _max, p=curr_p):
            try:
                vsb.rangeChanged.disconnect(_on_range_ready)
            except Exception:
                pass
            _force_jump(p)

        vsb.rangeChanged.connect(_on_range_ready)
        QTimer.singleShot(150, lambda: _force_jump(curr_p))
        QTimer.singleShot(500, lambda: _force_jump(curr_p))

    def _show_page_hud(self, page_num: int) -> None:
        p_count = self.doc.pageCount() if self.doc else 1
        if not self._hud_label:
            self._hud_label = QLabel(self.view)
            self._hud_label.setAlignment(Qt.AlignCenter)
            self._hud_label.setStyleSheet("""
                background-color: rgba(14, 21, 36, 0.88);
                color: #58A6FF;
                font-size: 12px;
                font-weight: bold;
                border: 1px solid #283A5A;
                border-radius: 14px;
                padding: 4px 16px;
            """)
        self._hud_label.setText(f"Seite {page_num} / {p_count}")
        self._hud_label.adjustSize()
        vp = self.view.viewport() if self.view else None
        if vp:
            w = self._hud_label.width()
            h = self._hud_label.height()
            self._hud_label.move((vp.width() - w) // 2, vp.height() - h - 28)
            self._hud_label.show()
            self._hud_label.raise_()
            self._hud_timer.start(1400)

    def _hide_page_hud(self) -> None:
        if self._hud_label:
            self._hud_label.hide()

    def _toggle_search_bar(self, checked: Optional[bool] = None) -> None:
        if checked is None:
            is_visible = not self.search_bar_frame.isVisible()
        else:
            is_visible = checked
        self.search_bar_frame.setVisible(is_visible)
        self.btn_search.setChecked(is_visible)
        if is_visible:
            self.input_search.setFocus()
            self.input_search.selectAll()
        else:
            if self.search_model:
                self.search_model.setSearchString("")
            self.lbl_search_count.setText("")
            self._current_search_match_idx = -1
            self._total_search_matches = 0
            self._last_searched_query = ""

    def _on_search_query_changed(self, text: str) -> None:
        # Reset match indicators without jumping or moving view focus
        query = text.strip()
        if not query:
            if self.search_model:
                self.search_model.setSearchString("")
            self.lbl_search_count.setText("")
            self._current_search_match_idx = -1
            self._total_search_matches = 0
            self._last_searched_query = ""
        else:
            if query != getattr(self, "_last_searched_query", ""):
                self.lbl_search_count.setText("Eingabe mit Enter bestätigen...")

    def _on_search_count_changed(self) -> None:
        if not self.search_model:
            return
        query = self.input_search.text().strip()
        if not query:
            return
        total = self.search_model.count()
        self._total_search_matches = total
        if total == 0:
            self.lbl_search_count.setText("Keine Treffer")
            self._current_search_match_idx = -1
        else:
            if self._current_search_match_idx < 0 or self._current_search_match_idx >= total:
                self._current_search_match_idx = 0
                self.lbl_search_count.setText(f"1 von {total} Treffern")
                self._jump_to_search_result(0)
            else:
                self.lbl_search_count.setText(f"{self._current_search_match_idx + 1} von {total} Treffern")

    def _on_search_return_pressed(self) -> None:
        if not self.search_model:
            return
        query = self.input_search.text().strip()
        if not query:
            return

        last_query = getattr(self, "_last_searched_query", "")
        if query != last_query:
            # Start fresh search for new query
            self._last_searched_query = query
            self._current_search_match_idx = 0
            self.lbl_search_count.setText("Suche läuft...")
            self.search_model.setSearchString(query)
            # If model already has results synchronously, jump immediately
            total = self.search_model.count()
            self._total_search_matches = total
            if total > 0:
                self.lbl_search_count.setText(f"1 von {total} Treffern")
                self._jump_to_search_result(0)
        else:
            # Cycle to next match on consecutive Enter presses
            self._search_next()

    def _search_next(self) -> None:
        if not self.search_model:
            return
        total = self.search_model.count()
        self._total_search_matches = total
        if total <= 0:
            return
        self._current_search_match_idx = (self._current_search_match_idx + 1) % total
        self.lbl_search_count.setText(f"{self._current_search_match_idx + 1} von {total} Treffern")
        self._jump_to_search_result(self._current_search_match_idx)

    def _search_prev(self) -> None:
        if not self.search_model:
            return
        total = self.search_model.count()
        self._total_search_matches = total
        if total <= 0:
            return
        self._current_search_match_idx = (self._current_search_match_idx - 1) % total
        self.lbl_search_count.setText(f"{self._current_search_match_idx + 1} von {total} Treffern")
        self._jump_to_search_result(self._current_search_match_idx)

    def _jump_to_search_result(self, match_idx: int) -> None:
        if not self.search_model or match_idx < 0 or match_idx >= self.search_model.count():
            return
        link = self.search_model.resultAtIndex(match_idx)
        if link and link.isValid():
            p = link.page()
            self._jump_to_page(p + 1, keep_focus=True)
            # Sync search highlight on view
            if hasattr(self.view, "setCurrentSearchResultIndex"):
                try:
                    self.view.setCurrentSearchResultIndex(match_idx)
                except Exception:
                    pass

    def _populate_toc(self) -> None:
        if self._preloaded_toc is not None:
            self._apply_toc_items(self._preloaded_toc)
            return

        # Check global in-memory cache first for zero-wait rendering
        if self.file_path:
            norm_path = os.path.abspath(self.file_path)
            if norm_path in _TOC_CACHE:
                self._apply_toc_items(_TOC_CACHE[norm_path])
                return

        # Load TOC via QThread worker with Qt Signal delivery (parent=None so closing dialog never waits on blocked thread)
        self._toc_thread = TocLoaderWorker(self.file_path, parent=None)
        _retain_worker(self._toc_thread)
        self._toc_thread.finished_toc.connect(self._apply_toc_items)
        self._toc_thread.finished.connect(self._toc_thread.deleteLater)
        self._toc_thread.start()

    def _apply_toc_items(self, toc_items: List) -> None:
        if self._is_closing:
            return
        self.tree_toc.setUpdatesEnabled(False)
        self.tree_toc.clear()
        if not toc_items:
            empty_item = QTreeWidgetItem(["(Kein Inhaltsverzeichnis verfügbar)"])
            empty_item.setDisabled(True)
            self.tree_toc.addTopLevelItem(empty_item)
            self.tree_toc.setUpdatesEnabled(True)
            return

        stack = {}
        for item_data in toc_items:
            lvl = item_data[0]
            title = item_data[1]
            target_p = item_data[2]
            printed_p = item_data[3] if len(item_data) > 3 else target_p

            # Clean and modern display label: strip dot leaders and formatting noise
            clean_title = re.sub(r'[\.\s·]{2,}\.?$', '', str(title)).strip()
            item = QTreeWidgetItem([f"{clean_title} (S. {printed_p})"])
            item.setData(0, Qt.UserRole, target_p)

            if lvl == 1 or (lvl - 1) not in stack:
                self.tree_toc.addTopLevelItem(item)
            else:
                stack[lvl - 1].addChild(item)
            stack[lvl] = item

        for i in range(self.tree_toc.topLevelItemCount()):
            self.tree_toc.topLevelItem(i).setExpanded(True)
        self.tree_toc.setUpdatesEnabled(True)

    def _on_toc_item_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        page = item.data(0, Qt.UserRole)
        if page:
            p_int = max(1, int(page))
            if self._toc_page_offset is None and self.file_path and os.path.exists(self.file_path):
                self._toc_page_offset = self._detect_toc_page_offset(item.text(0), p_int)
            offset = self._toc_page_offset or 0
            self._jump_to_page(max(1, p_int + offset))

    def _detect_toc_page_offset(self, raw_title: str, printed_page: int) -> int:
        """Detects front-matter page offset when TOC was parsed from printed page numbers."""
        try:
            import re
            import pymupdf
            clean_t = re.sub(r"\s*\(S\.\s*\d+\)\s*$", "", raw_title).strip()
            # Strip leading numbering like '1.1 ' or '2 '
            clean_t = re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", clean_t).strip()
            if len(clean_t) < 5:
                return 0
            doc = pymupdf.open(self.file_path)
            start_idx = max(0, printed_page - 1)
            end_idx = min(doc.page_count, start_idx + 45)
            needle = clean_t[:28].lower()
            for idx in range(start_idx, end_idx):
                txt = doc[idx].get_text("text").lower()
                if needle in txt:
                    doc.close()
                    return (idx + 1) - printed_page
            doc.close()
        except Exception:
            pass
        return 0

    def _update_page_input(self, page_num: int) -> None:
        self.spin_page.blockSignals(True)
        self.spin_page.setText(str(page_num))
        self.spin_page.blockSignals(False)

    def _jump_to_page(self, page_num: int, keep_focus: bool = False) -> None:
        p_count = self.doc.pageCount()
        if p_count <= 0:
            return
        idx = max(0, min(page_num - 1, p_count - 1))
        self._is_jumping = True
        self._update_page_input(idx + 1)
        self.view.pageNavigator().jump(idx, QPointF(0, 0), self.view.pageNavigator().currentZoom())
        self._is_jumping = False
        self._record_progress(idx + 1)
        self._update_bookmark_button_state(idx + 1)
        self._sync_active_thumbnail(idx)
        if not keep_focus:
            self.view.setFocus()

    def _on_pdf_page_changed(self, page_index: int) -> None:
        current_p = page_index + 1
        if not self._is_jumping:
            self._update_page_input(current_p)
            self._record_progress(current_p)
            self._update_bookmark_button_state(current_p)
            self._sync_active_thumbnail(page_index)
            if self.view and self.view.pageMode() == QPdfView.PageMode.MultiPage:
                self._show_page_hud(current_p)

    def _sync_active_thumbnail(self, page_index: int) -> None:
        if hasattr(self, "list_thumbnails") and self.list_thumbnails.count() > page_index:
            self.list_thumbnails.blockSignals(True)
            self.list_thumbnails.setCurrentRow(page_index)
            self.list_thumbnails.blockSignals(False)

    def _on_page_input_submitted(self) -> None:
        txt = self.spin_page.text().strip()
        if txt.isdigit():
            val = int(txt)
            p_count = self.doc.pageCount() if self.doc else 1
            val = max(1, min(val, p_count))
            self._jump_to_page(val)
        else:
            cur = self.view.pageNavigator().currentPage() + 1
            self._update_page_input(cur)

    def _on_spin_page_changed(self, val: int) -> None:
        if not self._is_jumping:
            self._jump_to_page(val)

    def _prev_page(self) -> None:
        cur = self.view.pageNavigator().currentPage()
        if cur > 0:
            self._jump_to_page(cur)

    def _next_page(self) -> None:
        cur = self.view.pageNavigator().currentPage()
        if cur < self.doc.pageCount() - 1:
            self._jump_to_page(cur + 2)

    def _zoom_in(self) -> None:
        cur = self.view.pageNavigator().currentPage()
        self._is_jumping = True
        self.view.setZoomMode(QPdfView.ZoomMode.Custom)
        self.view.setZoomFactor(self.view.zoomFactor() * 1.15)
        if cur >= 0:
            self.view.pageNavigator().jump(cur, QPointF(0, 0), self.view.zoomFactor())
            self._update_page_input(cur + 1)
        self._is_jumping = False

    def _zoom_out(self) -> None:
        cur = self.view.pageNavigator().currentPage()
        self._is_jumping = True
        self.view.setZoomMode(QPdfView.ZoomMode.Custom)
        self.view.setZoomFactor(self.view.zoomFactor() / 1.15)
        if cur >= 0:
            self.view.pageNavigator().jump(cur, QPointF(0, 0), self.view.zoomFactor())
            self._update_page_input(cur + 1)
        self._is_jumping = False

    def _fit_width(self) -> None:
        cur = self.view.pageNavigator().currentPage()
        self._is_jumping = True
        self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        if cur >= 0:
            self.view.pageNavigator().jump(cur, QPointF(0, 0), self.view.zoomFactor())
            self._update_page_input(cur + 1)
        self._is_jumping = False

    def _toggle_toc_panel(self) -> None:
        self.toc_panel.setVisible(self.btn_toggle_toc.isChecked())

    def _toggle_notes_panel(self) -> None:
        self.notes_panel.setVisible(self.btn_toggle_notes.isChecked())

    def _record_progress(self, page_num: int) -> None:
        if self.book_id:
            update_reading_progress(self.book_id, page_num)
            self.progress_updated.emit(self.book_id, page_num)

    def _copy_page_text(self) -> None:
        """Extracts and copies raw readable text from the current page into system clipboard."""
        curr_p = self.view.pageNavigator().currentPage() + 1
        page_text = ""
        try:
            import fitz
            doc = fitz.open(self.file_path)
            if 0 <= (curr_p - 1) < len(doc):
                page_text = doc[curr_p - 1].get_text("text").strip()
            doc.close()
        except Exception:
            pass

        if not page_text and self.doc:
            try:
                sel = self.doc.getAllText(curr_p - 1)
                if sel and sel.text():
                    page_text = sel.text().strip()
            except Exception:
                pass

        if not page_text:
            QMessageBox.information(
                self,
                "Text kopieren",
                f"Auf Seite {curr_p} wurde kein digitaler Text gefunden (möglicherweise ein Scan ohne OCR).\n"
                f"Du kannst die Datei in Edge öffnen, um optische Werkzeuge zu nutzen."
            )
            return

        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(page_text)
            self.btn_copy_text.setText("✓")
            from PySide6.QtCore import QTimer
            QTimer.singleShot(2000, lambda: self.btn_copy_text.setText("📋"))

    def _open_in_edge(self) -> None:
        curr_p = self.view.pageNavigator().currentPage() + 1
        open_pdf_in_edge(self.file_path, page=curr_p)

    def _ask_ai(self, mode: str) -> None:
        self.notes_panel.setVisible(True)
        self.btn_toggle_notes.setChecked(True)

        curr_p = self.view.pageNavigator().currentPage() + 1
        # Extract text of current page using PyMuPDF
        import fitz
        page_text = ""
        try:
            doc = fitz.open(self.file_path)
            if 0 <= (curr_p - 1) < len(doc):
                page_text = doc[curr_p - 1].get_text("text").strip()
            doc.close()
        except Exception:
            pass

        if not page_text:
            self.txt_ai_response.setPlainText(f"Konnte auf Seite {curr_p} keinen auslesbaren Text ermitteln.")
            return

        self.txt_ai_response.setPlainText(f"⏳ KI analysiert Seite {curr_p}...")
        self._explainer_thread = AiExplainerWorker(self.book_title, page_text, prompt_mode=mode, parent=self)
        self._explainer_thread.finished_explanation.connect(lambda resp: self.txt_ai_response.setPlainText(resp))
        self._explainer_thread.error_occurred.connect(lambda err: self.txt_ai_response.setPlainText(f"Fehler bei KI-Analyse:\n{err}"))
        self._explainer_thread.start()

    def _add_current_page_note(self) -> None:
        text = self.input_new_note.text().strip()
        if not text:
            return
        curr_p = self.view.pageNavigator().currentPage() + 1
        add_book_note(self.book_id, text, page_number=curr_p)
        self.input_new_note.clear()
        self._refresh_notes_list()

    def _refresh_notes_list(self) -> None:
        while self.notes_layout.count() > 0:
            item = self.notes_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        notes = get_book_notes(self.book_id) if self.book_id else []
        if not notes:
            lbl_empty = QLabel("Keine Notizen erfasst.")
            lbl_empty.setStyleSheet("color: #6E7681; font-style: italic; font-size: 11px;")
            self.notes_layout.addWidget(lbl_empty)
            self.notes_layout.addStretch()
            return

        for n in notes:
            card = QFrame()
            card.setStyleSheet("""
                QFrame {
                    background-color: #121826;
                    border: 1px solid #232F48;
                    border-radius: 4px;
                    padding: 4px 6px;
                }
            """)
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(6, 4, 6, 4)
            c_lay.setSpacing(2)

            top_row = QHBoxLayout()
            p_val = n.get("page_number")
            lbl_p = QLabel(f"Seite {p_val}" if p_val else "Notiz")
            lbl_p.setFont(QFont("Segoe UI", 8, QFont.Bold))
            lbl_p.setStyleSheet("color: #58A6FF; border: none; background: transparent;")
            top_row.addWidget(lbl_p)
            top_row.addStretch()

            btn_del = QPushButton("×")
            btn_del.setFixedSize(18, 18)
            btn_del.setCursor(Qt.PointingHandCursor)
            btn_del.setStyleSheet("color: #FF7B72; font-weight: bold; border: none; background: transparent;")
            btn_del.clicked.connect(lambda _, nid=n["id"]: self._delete_note(nid))
            top_row.addWidget(btn_del)
            c_lay.addLayout(top_row)

            lbl_txt = QLabel(n.get("note_text", ""))
            lbl_txt.setFont(QFont("Segoe UI", 9))
            lbl_txt.setStyleSheet("color: #F0F6FC; border: none; background: transparent;")
            lbl_txt.setWordWrap(True)
            c_lay.addWidget(lbl_txt)

            self.notes_layout.addWidget(card)

        self.notes_layout.addStretch()

    def _delete_note(self, note_id: int) -> None:
        delete_book_note(note_id)
        self._refresh_notes_list()

    def _toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.btn_fullscreen.setText("  ⛶ Vollbild")
        else:
            self.showFullScreen()
            self.btn_fullscreen.setText("  ⛶ Fenster")

    def eventFilter(self, watched, event) -> bool:
        if self.view and watched == self.view.viewport():
            if self._selection_overlay and event.type() in (QEvent.Resize, QEvent.Move, QEvent.Paint):
                self._selection_overlay.setGeometry(self.view.viewport().rect())
                self._selection_overlay.update()
            if self._dim_overlay and self._dim_overlay.isVisible() and event.type() in (QEvent.Resize, QEvent.Move):
                self._dim_overlay.setGeometry(self.view.viewport().rect())
                self._dim_overlay.raise_()

            # Middle mouse button drag-panning
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.MiddleButton:
                self._pan_start = event.pos()
                self.view.viewport().setCursor(Qt.ClosedHandCursor)
                return True
            if event.type() == QEvent.MouseMove and self._pan_start is not None:
                delta = event.pos() - self._pan_start
                self._pan_start = event.pos()
                hsb = self.view.horizontalScrollBar()
                vsb = self.view.verticalScrollBar()
                hsb.setValue(hsb.value() - delta.x())
                vsb.setValue(vsb.value() - delta.y())
                return True
            if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.MiddleButton and self._pan_start is not None:
                self._pan_start = None
                self.view.viewport().unsetCursor()
                return True

            if event.type() == QEvent.Wheel and self.view.pageMode() == QPdfView.PageMode.SinglePage:
                delta_y = event.angleDelta().y()
                vsb = self.view.verticalScrollBar()
                now = time.time()
                last_jump = getattr(self, "_last_wheel_page_jump", 0.0)

                # Transition to next page when scrolling down past the bottom
                if delta_y < 0 and vsb.value() >= vsb.maximum() and (now - last_jump > 0.22):
                    cur = self.view.pageNavigator().currentPage()
                    if self.doc and cur < self.doc.pageCount() - 1:
                        self._last_wheel_page_jump = now
                        self._jump_to_page(cur + 2)
                        QTimer.singleShot(0, lambda: self.view.verticalScrollBar().setValue(0))
                        return True

                # Transition to previous page when scrolling up past the top
                elif delta_y > 0 and vsb.value() <= vsb.minimum() and (now - last_jump > 0.22):
                    cur = self.view.pageNavigator().currentPage()
                    if cur > 0:
                        self._last_wheel_page_jump = now
                        self._jump_to_page(cur)
                        QTimer.singleShot(0, lambda: self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum()))
                        return True

        return super().eventFilter(watched, event)

    def _page_layout(self) -> List[Tuple[int, QRectF]]:
        """Mirror QPdfView's internal page layout in content coordinates."""
        vp = self.view.viewport()
        m = self.view.documentMargins() if hasattr(self.view, "documentMargins") else None
        ml, mt, mr, mb = (m.left(), m.top(), m.right(), m.bottom()) if m else (6, 6, 6, 6)
        spacing = self.view.pageSpacing()
        dpi_scale = self.view.logicalDpiX() / 72.0
        mode = self.view.zoomMode()
        count = self.doc.pageCount()
        if count <= 0:
            return []
        if self.view.pageMode() == QPdfView.PageMode.MultiPage:
            pages = range(count)
        else:
            pages = [max(0, self.view.pageNavigator().currentPage())]

        sized: List[Tuple[int, float, float]] = []
        for i in pages:
            ps = self.doc.pagePointSize(i)
            if ps.width() <= 0 or ps.height() <= 0:
                sized.append((i, 0.0, 0.0))
                continue
            if mode == QPdfView.ZoomMode.FitToWidth:
                s = (vp.width() - ml - mr) / ps.width()
            elif mode == QPdfView.ZoomMode.FitInView:
                s = min((vp.width() - ml - mr) / ps.width(), (vp.height() - mt - mb) / ps.height())
            else:
                s = self.view.zoomFactor() * dpi_scale
            sized.append((i, float(int(ps.width() * s)), float(int(ps.height() * s))))

        max_w = max((w for _, w, _ in sized), default=0.0)
        content_w = max(float(vp.width()), max_w + ml + mr)
        y = float(mt)
        out: List[Tuple[int, QRectF]] = []
        for i, w, h in sized:
            out.append((i, QRectF((content_w - w) / 2.0, y, w, h)))
            y += h + spacing
        return out

    def _viewport_to_pdf(self, pos: QPoint, force_page: int = -1) -> Optional[Tuple[int, QPointF]]:
        """Map viewport pixel to (page_index, point in PDF points)."""
        sx = self.view.horizontalScrollBar().value()
        sy = self.view.verticalScrollBar().value()
        cx, cy = pos.x() + sx, pos.y() + sy
        layout = self._page_layout()
        target = None
        for idx, rect in layout:
            if force_page >= 0:
                if idx == force_page:
                    target = (idx, rect)
                    break
            elif rect.top() <= cy <= rect.bottom() + self.view.pageSpacing():
                target = (idx, rect)
                break
        if not target:
            return None
        idx, rect = target
        ps = self.doc.pagePointSize(idx)
        if rect.width() <= 0 or rect.height() <= 0:
            return None
        px = (cx - rect.left()) * ps.width() / rect.width()
        py = (cy - rect.top()) * ps.height() / rect.height()
        px = min(max(px, 0.0), ps.width())
        py = min(max(py, 0.0), ps.height())
        return idx, QPointF(px, py)

    def _get_page_lines(self, page: int) -> List[Tuple[float, float, float, float]]:
        """Cached line bounding boxes (x0, y0, x1, y1) for snapping selection height."""
        if not hasattr(self, "_lines_cache"):
            self._lines_cache = {}
        if page in self._lines_cache:
            return self._lines_cache[page]
        lines = []
        try:
            import fitz
            doc = fitz.open(self.file_path)
            if 0 <= page < len(doc):
                td = doc[page].get_text("dict")
                for block in td.get("blocks", []):
                    for l in block.get("lines", []):
                        lines.append(l["bbox"])
            doc.close()
        except Exception:
            pass
        self._lines_cache[page] = lines
        return lines

    def _pdf_polys_to_viewport(self, page: int, polys: List[QPolygonF]) -> List[QRectF]:
        """Map selection polygons (PDF points) back to viewport pixels with typographic line-clustering and clean visual bounding."""
        rect = next((r for i, r in self._page_layout() if i == page), None)
        if rect is None:
            return []
        ps = self.doc.pagePointSize(page)
        if ps.width() <= 0 or ps.height() <= 0:
            return []
        sx_scale = rect.width() / ps.width()
        sy_scale = rect.height() / ps.height()
        ox = rect.left() - self.view.horizontalScrollBar().value()
        oy = rect.top() - self.view.verticalScrollBar().value()

        # Step 1: Collect valid glyph bounding boxes in PDF points
        valid_boxes: List[QRectF] = []
        for poly in polys:
            br = poly.boundingRect()
            if br.width() > 0.3 and br.height() > 0.3:
                valid_boxes.append(br)

        if not valid_boxes:
            return []

        # Step 2: Cluster adjacent character bounding boxes into visual text lines
        line_clusters: List[Dict[str, Any]] = []
        for br in valid_boxes:
            br_h = max(br.height(), 8.0)
            cy = (br.top() + br.bottom()) / 2.0
            matched_idx = -1
            best_diff = 9999.0
            for idx, cl in enumerate(line_clusters):
                cl_cy = (cl["top"] + cl["bottom"]) / 2.0
                cl_h = max(cl["bottom"] - cl["top"], 8.0)
                # Adaptive vertical line threshold: proportional to text font size (65% of line height)
                thresh = max(cl_h, br_h) * 0.65
                diff = abs(cy - cl_cy)
                if diff <= thresh and diff < best_diff:
                    # Also check vertical overlap
                    overlap = min(br.bottom(), cl["bottom"]) - max(br.top(), cl["top"])
                    if overlap > 0.0 or diff <= 5.0:
                        best_diff = diff
                        matched_idx = idx

            if matched_idx >= 0:
                cl = line_clusters[matched_idx]
                cl["rects"].append(br)
                cl["top"] = min(cl["top"], br.top())
                cl["bottom"] = max(cl["bottom"], br.bottom())
            else:
                line_clusters.append({"top": br.top(), "bottom": br.bottom(), "rects": [br]})

        # Step 3: Within each line, sort boxes horizontally and merge contiguous segments
        mapped_segments: List[QRectF] = []
        for cl in line_clusters:
            cl["rects"].sort(key=lambda r: r.left())
            cl_top = cl["top"]
            cl_bottom = cl["bottom"]
            cl_h = max(cl_bottom - cl_top, 8.0)
            # Gentle vertical padding (6%) so text lines don't bleed into each other
            pad_v = cl_h * 0.06
            cl_top_padded = cl_top - pad_v
            cl_bottom_padded = cl_bottom + pad_v
            line_height = cl_bottom_padded - cl_top_padded

            merged_line_boxes: List[QRectF] = []
            for r in cl["rects"]:
                norm_r = QRectF(r.left(), cl_top_padded, r.width(), line_height)
                if not merged_line_boxes:
                    merged_line_boxes.append(norm_r)
                else:
                    prev = merged_line_boxes[-1]
                    # Dynamic inter-word gap bridge: proportional to line font size (up to 75% of line height, e.g. 8-12 pt)
                    # This cleanly bridges spaces in justifications, tables of contents, and glossaries without creating gaps
                    max_word_gap = max(10.0, line_height * 0.75)
                    if norm_r.left() <= prev.right() + max_word_gap:
                        merged_line_boxes[-1] = prev.united(norm_r)
                    else:
                        merged_line_boxes.append(norm_r)

            # Map from PDF point space to current viewport pixel coordinates
            for mb in merged_line_boxes:
                vx = ox + mb.left() * sx_scale
                vy = oy + mb.top() * sy_scale
                vw = mb.width() * sx_scale
                vh = mb.height() * sy_scale
                mapped_segments.append(QRectF(vx, vy, vw, vh))

        return mapped_segments

    def _on_text_selection_finished(self, text: str) -> None:
        """Called when mouse release completes text selection."""
        if not text:
            return
        # Display selected snippet in AI assistant area without taking focus away
        if hasattr(self, "txt_ai_response"):
            import html
            escaped_text = html.escape(text)
            self.txt_ai_response.setHtml(
                f"<div style='font-family: -apple-system, BlinkMacSystemFont, Segoe UI, Roboto; font-size: 12px;'>"
                f"  <div style='color: #8B949E; font-size: 10px; font-weight: bold; text-transform: uppercase; margin-bottom: 6px; letter-spacing: 0.5px;'>📌 Markierter Text</div>"
                f"  <div style='background-color: #162035; border: 1px solid #233554; border-radius: 6px; padding: 10px; color: #F0F6FC; line-height: 1.4;'>"
                f"    &bdquo;{escaped_text}&ldquo;"
                f"  </div>"
                f"</div>"
            )

    def _show_selection_context_menu(self, global_pos: QPoint, text: str) -> None:
        if not text:
            # If nothing was selected via drag, allow copying the whole page
            menu = QMenu(self)
            menu.setStyleSheet("""
                QMenu {
                    background-color: #162035;
                    color: #F0F6FC;
                    border: 1px solid #304163;
                    border-radius: 6px;
                    padding: 4px;
                }
                QMenu::item {
                    padding: 6px 16px;
                    border-radius: 4px;
                }
                QMenu::item:selected {
                    background-color: #1F6FEB;
                    color: #FFFFFF;
                }
            """)
            act_copy_page = menu.addAction("📋 Ganze Seite kopieren")
            act_copy_page.triggered.connect(self._copy_page_text)
            menu.exec(global_pos)
            return

        menu = QMenu(self)
        menu.setStyleSheet("""
            QMenu {
                background-color: #162035;
                color: #F0F6FC;
                border: 1px solid #304163;
                border-radius: 6px;
                padding: 4px;
            }
            QMenu::item {
                padding: 6px 16px;
                border-radius: 4px;
            }
            QMenu::item:selected {
                background-color: #1F6FEB;
                color: #FFFFFF;
            }
        """)

        act_copy = menu.addAction("📋 Markierten Text kopieren")
        act_copy.triggered.connect(lambda: self._copy_specific_text(text))

        menu.addSeparator()
        act_trans = menu.addAction("🌐 Auf Deutsch übersetzen (DeepL / Neural MML)")
        act_trans.triggered.connect(lambda: self._lookup_on_text(text, mode="translate"))

        act_dict = menu.addAction("📖 Im Fachwörterbuch nachschlagen (Dict.cc)")
        act_dict.triggered.connect(lambda: self._lookup_on_text(text, mode="dictionary"))

        menu.addSeparator()
        # Text selection context menu (AI explainer removed)

        act_summarize = menu.addAction("📑 Auszug durch KI zusammenfassen")
        act_summarize.triggered.connect(lambda: self._ask_ai_on_text(text, mode="summarize"))

        menu.addSeparator()
        act_note = menu.addAction("✏️ Als Notiz anheften")
        act_note.triggered.connect(lambda: self._create_note_from_text(text))

        menu.exec(global_pos)

    def _copy_specific_text(self, text: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(text)
            self.btn_copy_text.setText("✓")
            from PySide6.QtCore import QTimer
            QTimer.singleShot(2000, lambda: self.btn_copy_text.setText("📋"))

    def _trigger_dictionary_or_translate(self, mode: str = "auto") -> None:
        text = ""
        if hasattr(self, "_selection_overlay") and self._selection_overlay._selected_text:
            text = self._selection_overlay._selected_text.strip()
        if not text:
            # Fallback: prompt or use clipboard if contains text
            clipboard = QApplication.clipboard()
            clip_text = clipboard.text().strip() if clipboard else ""
            if clip_text and len(clip_text) < 1500:
                text = clip_text
        if not text:
            self.notes_panel.setVisible(True)
            self.btn_toggle_notes.setChecked(True)
            self.txt_ai_response.setPlainText("ℹ️ Bitte markiere zuerst einen Text im PDF, den du übersetzen oder im Wörterbuch nachschlagen möchtest.")
            return
        self._lookup_on_text(text, mode=mode)

    def _lookup_on_text(self, text: str, mode: str = "auto") -> None:
        self.notes_panel.setVisible(True)
        self.btn_toggle_notes.setChecked(True)
        lbl = "Wörterbuch-Eintrag" if mode == "dictionary" else "Fachübersetzung"
        clean_snippet = text[:80] + ("..." if len(text) > 80 else "")
        self.txt_ai_response.setHtml(
            f"<div style='color: #8B949E; font-size: 12px; font-family: -apple-system, BlinkMacSystemFont, Segoe UI, Roboto;'>"
            f"  <div style='color: #58A6FF; font-weight: bold; margin-bottom: 6px;'>⏳ Lade {lbl}...</div>"
            f"  <div style='background-color: #162035; border: 1px solid #233554; border-radius: 6px; padding: 6px 10px; font-style: italic; color: #8B949E;'>&bdquo;{clean_snippet}&ldquo;</div>"
            f"</div>"
        )
        self._dict_thread = AcademicDictionaryWorker(text, mode=mode, parent=self)
        self._dict_thread.finished_result.connect(lambda hdr, resp: self.txt_ai_response.setHtml(resp))
        self._dict_thread.error_occurred.connect(lambda err: self.txt_ai_response.setHtml(f"<div style='color: #F85149;'><b>Fehler beim Nachschlagen:</b><br>{err}</div>"))
        self._dict_thread.start()

    def _ask_ai_on_text(self, text: str, mode: str = "explain") -> None:
        self.notes_panel.setVisible(True)
        self.btn_toggle_notes.setChecked(True)
        clean_snippet = text[:100] + ("..." if len(text) > 100 else "")
        self.txt_ai_response.setHtml(
            f"<div style='color: #8B949E; font-size: 12px; font-family: -apple-system, BlinkMacSystemFont, Segoe UI, Roboto;'>"
            f"  <div style='color: #E3B341; font-weight: bold; margin-bottom: 6px;'>⏳ KI analysiert Auszug...</div>"
            f"  <div style='background-color: #162035; border: 1px solid #233554; border-radius: 6px; padding: 6px 10px; font-style: italic; color: #8B949E;'>&bdquo;{clean_snippet}&ldquo;</div>"
            f"</div>"
        )
        self._explainer_thread = AiExplainerWorker(self.book_title, text, prompt_mode=mode, parent=self)
        self._explainer_thread.finished_explanation.connect(lambda resp: self.txt_ai_response.setMarkdown(resp))
        self._explainer_thread.error_occurred.connect(lambda err: self.txt_ai_response.setHtml(f"<div style='color: #F85149;'><b>Fehler bei KI-Analyse:</b><br>{err}</div>"))
        self._explainer_thread.start()

    def _create_note_from_text(self, text: str) -> None:
        curr_p = self.view.pageNavigator().currentPage() + 1
        add_book_note(self.book_id, text, page_number=curr_p)
        self._refresh_notes_list()
        self.notes_panel.setVisible(True)
        self.btn_toggle_notes.setChecked(True)

    def _setup_shortcuts(self) -> None:
        shortcut_esc = QShortcut(QKeySequence(Qt.Key_Escape), self)
        shortcut_esc.activated.connect(self.accept)

        shortcut_f11 = QShortcut(QKeySequence(Qt.Key_F11), self)
        shortcut_f11.activated.connect(self._toggle_fullscreen)

        # Page navigation (Left, Right, PageUp, PageDown, J, K, Space)
        QShortcut(QKeySequence(Qt.Key_Left), self).activated.connect(self._prev_page)
        QShortcut(QKeySequence(Qt.Key_Right), self).activated.connect(self._next_page)
        QShortcut(QKeySequence(Qt.Key_PageUp), self).activated.connect(self._prev_page)
        QShortcut(QKeySequence(Qt.Key_PageDown), self).activated.connect(self._next_page)
        QShortcut(QKeySequence(Qt.Key_J), self).activated.connect(self._next_page)
        QShortcut(QKeySequence(Qt.Key_K), self).activated.connect(self._prev_page)

        # First / Last Page (Home / End)
        QShortcut(QKeySequence(Qt.Key_Home), self).activated.connect(lambda: self._jump_to_page(1))
        QShortcut(QKeySequence(Qt.Key_End), self).activated.connect(lambda: self._jump_to_page(self.doc.pageCount()))

        # Zoom Shortcuts (+ / -)
        QShortcut(QKeySequence("Ctrl+="), self).activated.connect(self._zoom_in)
        QShortcut(QKeySequence("Ctrl++"), self).activated.connect(self._zoom_in)
        QShortcut(QKeySequence("Ctrl+-"), self).activated.connect(self._zoom_out)
        QShortcut(QKeySequence("Ctrl+0"), self).activated.connect(self._fit_width)

        # Copy Selection Shortcut (Ctrl+C)
        shortcut_copy = QShortcut(QKeySequence("Ctrl+C"), self)
        shortcut_copy.activated.connect(self._on_shortcut_copy)

        # Strg + F for Search Bar
        shortcut_find = QShortcut(QKeySequence("Ctrl+F"), self)
        shortcut_find.activated.connect(self._toggle_search_bar)

        # Strg + D for Bookmark Toggle
        shortcut_bookmark = QShortcut(QKeySequence("Ctrl+D"), self)
        shortcut_bookmark.activated.connect(self._toggle_bookmark)

    def _on_shortcut_copy(self) -> None:
        if self._selection_overlay:
            sel = self._selection_overlay.get_selected_text()
            if sel:
                self._copy_specific_text(sel)
                return
        self._copy_page_text()

    def _save_current_position(self) -> None:
        """Ensures the currently active viewing page is persistently saved before closing."""
        if hasattr(self, "center_stack") and self.center_stack.currentIndex() == 1:
            if hasattr(self, "view") and self.view and hasattr(self.view, "pageNavigator"):
                try:
                    curr_p = self.view.pageNavigator().currentPage() + 1
                    self._record_progress(curr_p)
                except Exception:
                    pass

    def _cleanup_resources(self) -> None:
        """Terminates all active worker threads and releases QtPdf resources cleanly without blocking UI."""
        self._is_closing = True
        try:
            if hasattr(self, "_stream_loader_thread") and self._stream_loader_thread:
                worker = self._stream_loader_thread
                self._stream_loader_thread = None
                worker.cancel()
                try:
                    worker.progress_changed.disconnect()
                    worker.file_ready.disconnect()
                    worker.error_occurred.disconnect()
                except Exception:
                    pass
            if hasattr(self, "_thumb_thread") and self._thumb_thread:
                t_worker = self._thumb_thread
                self._thumb_thread = None
                t_worker.cancel()
                try:
                    t_worker.thumbnail_ready.disconnect()
                except Exception:
                    pass
            if hasattr(self, "_toc_thread") and self._toc_thread:
                toc_worker = self._toc_thread
                self._toc_thread = None
                toc_worker.cancel()
                try:
                    toc_worker.finished_toc.disconnect()
                except Exception:
                    pass
            if hasattr(self, "_explainer_thread") and self._explainer_thread:
                exp_worker = self._explainer_thread
                self._explainer_thread = None
                try:
                    exp_worker.finished_explanation.disconnect()
                    exp_worker.error_occurred.disconnect()
                except Exception:
                    pass
                if exp_worker.isRunning():
                    _retain_worker(exp_worker)
            if hasattr(self, "_dict_thread") and self._dict_thread:
                dict_worker = self._dict_thread
                self._dict_thread = None
                try:
                    dict_worker.finished_result.disconnect()
                    dict_worker.error_occurred.disconnect()
                except Exception:
                    pass
                if dict_worker.isRunning():
                    _retain_worker(dict_worker)
        except Exception:
            pass

        try:
            if hasattr(self, "doc") and self.doc:
                self.doc.close()
        except Exception:
            pass

    def accept(self) -> None:
        self._save_current_position()
        self._cleanup_resources()
        super().accept()

    def reject(self) -> None:
        self._save_current_position()
        self._cleanup_resources()
        super().reject()

    def closeEvent(self, event) -> None:
        self._save_current_position()
        self._cleanup_resources()
        super().closeEvent(event)
