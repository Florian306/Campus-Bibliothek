"""Transparent text selection overlay for QPdfView."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget


class PdfSelectionOverlay(QWidget):
    """Transparent overlay capturing mouse drags over QPdfView to select and copy text."""

    text_selected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setMouseTracking(True)
        self.setCursor(Qt.IBeamCursor)
        self._is_selecting = False
        self._sel_page = 0
        self._start_pt = None
        self._sel_polys = []
        self._selected_text = ""

    def clear_selection(self) -> None:
        self._is_selecting = False
        self._sel_polys = []
        self._selected_text = ""
        self.update()

    def get_selected_text(self) -> str:
        return self._selected_text

    def paintEvent(self, event) -> None:
        if not self._sel_polys:
            return
        dlg = self.window()
        if not hasattr(dlg, "_pdf_polys_to_viewport"):
            return
        rects = dlg._pdf_polys_to_viewport(self._sel_page, self._sel_polys)
        if not rects:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setBrush(QColor(56, 139, 253, 85))
        painter.setPen(QPen(QColor(56, 139, 253, 150), 1))
        for r in rects:
            painter.drawRoundedRect(r, 2, 2)

    def _update_selection(self, pos) -> None:
        dlg = self.window()
        if not hasattr(dlg, "_viewport_to_pdf") or not getattr(dlg, "doc", None):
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
