"""Background QThread workers for PDF reader (TOC, thumbnails, stream loading, dictionary)."""

import os
import json
import urllib.parse
import urllib.request
import ssl
from typing import Any, Dict, List, Optional
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QImage
from core.config import load_config
from core.library_db import resolve_and_heal_book_path
from core.academic_dictionary import translate_text, lookup_dictionary, normalize_academic_text
from ai.pdf_extractor import extract_pdf_toc, _TOC_CACHE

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


