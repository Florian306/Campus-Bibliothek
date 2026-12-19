"""Smart ultra-fast PDF text, TOC, and metadata extraction.
Uses PyMuPDF (fitz) for C-accelerated instant parsing (<5ms) with graceful fallback to pypdf.
Extracts bookmarks, embedded XMP metadata, DOI, ISBN, and chapter titles.
"""

import os
import re
from typing import List, Optional, Tuple

# Attempt to load C-accelerated PyMuPDF engine
_HAS_FITZ = False
try:
    import pymupdf as fitz  # PyMuPDF
    _HAS_FITZ = True
except ImportError:
    try:
        import fitz
        _HAS_FITZ = True
    except ImportError:
        _HAS_FITZ = False

from pypdf import PdfReader


import threading

# Semaphore to strictly serialize PDF file reads and prevent choking cloud streaming providers (Google Drive / OneDrive)
_PDF_IO_SEMAPHORE = threading.Semaphore(1)


SERIES_OR_GENRE_KEYWORDS = {
    "kompakt", "vorkurs", "masterclass", "springer-lehrbuch", "springer", "spektrum",
    "lehrbuch", "studienbuch", "studium", "basiswissen", "prüfungswissen", "prüfungs-repetitorium",
    "repetitorium", "leitfaden", "skript", "vorlesung", "kurs", "grundkurs", "aufbaukurs",
    "handbuch", "taschenbuch", "lehr- und übungsbuch", "übungsbuch",
    "arbeitsbuch", "fallstudien", "edition", "mitteilung", "reihe", "band", "teil",
    "gesamtausgabe", "de gruyter", "pearson", "wiley", "oldenbourg", "vieweg", "hanser", "utb"
}

GENERIC_SECTION_TITLES = {
    "cover", "titelseite", "titelei", "vorsatz", "inhaltsverzeichnis", "inhalt", "contents",
    "table of contents", "vorwort", "preface", "foreword", "geleitwort", "geleitwort des herausgebers",
    "impressum", "gehe zu", "seite", "kapitel", "chapter", "abkürzungen", "abkürzungsverzeichnis",
    "siglen", "siglenverzeichnis", "editorische hinweise", "anmerkungen", "danksagung",
    "acknowledgments", "literatur", "literaturverzeichnis", "bibliografie", "register",
    "sachregister", "personenregister", "namenregister", "index", "glossar",
    "autorinnen und autoren", "autorinnen", "autoren", "über die autoren", "uber die autoren", "about the authors"
}


def sanitize_author_string(author: str) -> str:
    """Strips roles, brackets, and decorative symbols/emojis from author names."""
    if not author:
        return ""
    # Strip roles
    cleaned = re.sub(
        r'\[?\s*(?:Illustrator(?:in)?|Grafik(?:er)?|Redaktion|Red\.|Hrsg\.|Herausgeber|Fotograf(?:in)?|Bearb\.|Bearbeiter|Mitarb\.|Mitarbeiter)\s*\]?',
        '', author, flags=re.IGNORECASE
    )
    # Strip emojis and decorative symbols (hearts, stars, dingbats)
    cleaned = re.sub(r'[\u2600-\u27bf\U0001f300-\U0001f9ff♥★✦◆■▲●]+', '', cleaned)
    # Clean brackets and whitespace
    cleaned = re.sub(r'[{}\[\]\(\)]', '', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip(" ,.-_/;:")
    return cleaned


def extract_visual_title_and_author(doc) -> Tuple[Optional[str], Optional[str]]:
    """Inspects front-matter text spans and blocks with typographic font-size weighting
    to reliably separate book series/courses, actual titles, and genuine author names.
    """
    total_pages = len(doc)
    found_title = None
    found_author = None

    # Step 1: Check embedded metadata first if available
    try:
        meta = doc.metadata or {}
        raw_meta_author = str(meta.get("author") or "").replace('\x00', '').strip()
        raw_meta_title = str(meta.get("title") or "").replace('\x00', '').strip()

        # Sanitize metadata author
        if raw_meta_author:
            clean_m_auth = sanitize_author_string(raw_meta_author)
            if clean_m_auth.lower() not in ('sjoerg', 'admin', 'user', 'author', 'scan', 'root', 'unknown', 'alin.cason', 'fk') and len(clean_m_auth) >= 3:
                # Discard if it looks like software, filename or series
                if not re.search(r'\.(?:indd|indb|qxd|doc|docx|pdf)$', clean_m_auth, re.I) and not any(kw in clean_m_auth.lower() for kw in SERIES_OR_GENRE_KEYWORDS):
                    found_author = clean_m_auth

        # Sanitize metadata title
        if raw_meta_title and len(raw_meta_title) >= 4:
            is_bad_m_title = (
                bool(re.search(r'\.(?:indd|indb|qxd|qxp|doc|docx|tex|rtf|pdf|pmd)$', raw_meta_title, re.I))
                or bool(re.match(r'^(?:97[89]\d{10}|\d{9}[\dX]|\d{10,13})$', raw_meta_title))
                or any(j in raw_meta_title.lower() for j in ["titelei", "frontmatter", "cover", "impressum", "unbenannt", "untitled", "microsoft word"])
            )
            if not is_bad_m_title:
                found_title = raw_meta_title
    except Exception:
        pass

    # Helper to check if a string is purely a generic section header
    def is_generic_section(text_val: str) -> bool:
        norm = re.sub(r'[^a-z0-9äöüß ]+', ' ', text_val.lower()).strip()
        if norm in GENERIC_SECTION_TITLES:
            return True
        for sec in GENERIC_SECTION_TITLES:
            if norm == sec or norm.startswith(sec + " ") or norm.endswith(" " + sec):
                return True
        return False

    # Helper to check if a string is a series/course name rather than a person
    def is_series_or_course(text_val: str) -> bool:
        low = text_val.lower()
        return any(kw in low for kw in SERIES_OR_GENRE_KEYWORDS)

    # Helper to check if a string looks like a person's name
    def is_person_name(text_val: str) -> bool:
        if is_series_or_course(text_val) or is_generic_section(text_val):
            return False
        # Strip trailing city qualifiers (e.g. ", Ulm", ", Berlin", ", München")
        clean_val = re.sub(r',\s*[A-ZÄÖÜ][a-zäöüß]+(?:\s*\(.*?\))?$', '', text_val).strip()
        low = clean_val.lower()
        words = low.split()
        if not (2 <= len(words) <= 5):
            return False
        disallowed_name_suffixes = (
            "geschichte", "wissenschaft", "politik", "lehre", "theorie", "forschung",
            "praxis", "system", "modell", "analyse", "einführung", "grundlagen", "kompendium",
            "ökonomie", "soziologie", "philosophie", "psychologie", "pädagogik", "didaktik"
        )
        non_name_words = {
            "politische", "politischer", "politisches", "historische", "historischer",
            "allgemeine", "angewandte", "wirtschaftliche", "soziale", "rechtliche",
            "deutsche", "europäische", "internationale", "moderne", "digitale", "praktische",
            "copyediting", "herstellung", "lektorat", "programmleitung", "satz", "druck",
            "umschlag", "gestaltung", "layout", "grafik", "illustration", "fotografie",
            "heidelberg", "berlin", "stuttgart", "münchen", "new", "york", "tokyo", "ulm",
            "freiburg", "tübingen", "wiesbaden", "frankfurt", "hamburg", "köln", "bonn"
        }
        for w in words:
            w_clean = re.sub(r'[\.,;:]', '', w)
            if w_clean in non_name_words or any(w_clean.endswith(sfx) for sfx in disallowed_name_suffixes):
                return False
        orig_words = clean_val.split()
        for w in orig_words:
            w_clean = re.sub(r'[\.,;:]$', '', w)
            if not re.match(r'^[A-ZÄÖÜ][a-zäöüß]+(?:-[A-ZÄÖÜ][a-zäöüß]+)?$', w_clean) and not re.match(r'^[A-ZÄÖÜ]\.?$', w):
                return False
        return True

    # Step 2: Front-matter visual & imprint inspection (Check up to first 16 pages for title page & imprint)
    candidate_titles_by_size = []
    candidate_authors = []
    imprint_author = None
    imprint_title = None

    for p_no in range(min(8, total_pages)):
        try:
            page = doc[p_no]
            page_text = page.get_text("text")
            if not page_text or not page_text.strip():
                continue

            # Check for German DNB imprint / impressum patterns
            if not imprint_author or not imprint_title:
                if any(k in page_text for k in ["Deutsche Nationalbibliothek", "Bibliografische Information", "DNB", "CIP-Einheitsaufnahme"]):
                    dnb_match = re.search(r'([A-ZÄÖÜ][a-zäöüß]+(?:,\s*[A-ZÄÖÜ][a-zäöüß]+|\s+[A-ZÄÖÜ][a-zäöüß]+))\s*:\s*([^/:\r\n]{4,80})', page_text)
                    if dnb_match:
                        raw_a, raw_t = dnb_match.groups()
                        if not imprint_author and is_person_name(raw_a.replace(',', '')):
                            imprint_author = sanitize_author_string(raw_a)
                        if not imprint_title and len(raw_t.strip()) >= 4:
                            imprint_title = raw_t.strip()

                if not imprint_author:
                    auth_match = re.search(r'(?:Herausgegeben\s+von|Autoren?|Verfasser)\s*:\s*([A-ZÄÖÜ][a-zäöüß]+(?:\s+[A-ZÄÖÜ][a-zäöüß]+){1,3})', page_text, re.IGNORECASE)
                    if auth_match:
                        cand_a = auth_match.group(1).strip()
                        if is_person_name(cand_a):
                            imprint_author = sanitize_author_string(cand_a)

            # Exclude image blobs from dict extraction (avoids multi-second decode on scanned PDFs)
            page_dict = page.get_text("dict", flags=0)
            text_lines = []

            for b in page_dict.get("blocks", []):
                if b.get("type") != 0:  # text block only
                    continue
                for l in b.get("lines", []):
                    line_spans = l.get("spans", [])
                    if not line_spans:
                        continue
                    line_text = "".join(s.get("text", "") for s in line_spans).strip()
                    if not line_text:
                        continue
                    max_size = max(s.get("size", 10.0) for s in line_spans)
                    text_lines.append((line_text, max_size, b.get("bbox", (0, 0, 0, 0))))

            if not text_lines:
                continue

            # Filter junk lines
            valid_lines = []
            for lt, sz, bbox in text_lines:
                cand = re.sub(r'\s+', ' ', lt).strip()
                if not (3 <= len(cand) <= 120):
                    continue
                if any(k in cand.lower() for k in [
                    "http", "doi:", "isbn", "copyright", "©", "urheberrecht",
                    "alle rechte", "gespeichert", "ip ", "download", "druck:",
                    "satz:", "verlag", "bibliografische", "open-access", "for personal use",
                    "all rights reserved", "gesamtausgabe"
                ]):
                    continue
                if is_generic_section(cand):
                    continue
                if re.match(r'^\d+$', cand) or re.search(r'\.(?:indd|indb|qxd|doc|docx|pdf)$', cand, re.I):
                    continue
                # Discard table-of-contents dot leader rows (e.g. "Chapter ... 12")
                if re.search(r'(?:\.{3,}|\u2026)\s*\d+$', cand) or re.search(r'\t\s*\.{2,}', cand):
                    continue
                valid_lines.append((cand, sz, bbox))

            if not valid_lines:
                continue

            # Group adjacent lines with similar font sizes
            grouped_candidates = []
            curr_text = valid_lines[0][0]
            curr_size = valid_lines[0][1]

            for next_txt, next_sz, _ in valid_lines[1:]:
                if abs(curr_size - next_sz) <= max(curr_size, next_sz) * 0.15 and len(curr_text) + len(next_txt) < 110:
                    curr_text += " " + next_txt
                else:
                    grouped_candidates.append((curr_text.strip(), curr_size))
                    curr_text = next_txt
                    curr_size = next_sz
            if curr_text:
                grouped_candidates.append((curr_text.strip(), curr_size))

            # Find title candidates on this page
            page_title_cands = []
            for c in grouped_candidates:
                cand_text = c[0]
                if is_series_or_course(cand_text) or is_generic_section(cand_text):
                    continue
                if any(cand_text.lower().startswith(x) for x in ["prof.", "dr.", "von "]):
                    continue
                # Reject candidate if it contains edition/editor indicators (e.g. "Hrsg.", "3. Auflage")
                if re.search(r'\b(?:hrsg\.?|herausgeber|auflage|edition|bearb\.?|mitarb\.?)\b', cand_text, re.I):
                    continue
                # Reject if candidate is just person names (e.g. "Rolf Arnold Antonius Lipsmeier Matthias Rohs")
                if is_person_name(cand_text):
                    continue
                words = cand_text.split()
                if 2 <= len(words) <= 6 and all(is_person_name(w) or re.match(r'^[A-ZÄÖÜ][a-zäöüß]+$', w) for w in words):
                    # Likely a list of full author names without commas
                    if len(words) >= 4 and len(words) % 2 == 0:
                        continue
                if len(cand_text) >= 4:
                    page_title_cands.append(c)

            for cand_txt, sz in page_title_cands:
                clean_cand = cand_txt.replace("●", "-").strip()
                candidate_titles_by_size.append((clean_cand, sz, p_no))

            # Find author candidates on this page (inspect both atomic lines and grouped lines)
            author_lines_to_check = [(lt, sz) for lt, sz, _ in valid_lines] + grouped_candidates
            for cand_text, cand_sz in author_lines_to_check:
                if is_series_or_course(cand_text) or is_generic_section(cand_text):
                    continue
                cleaned_author_cand = re.sub(r'^(?:von|by|autor(?:en)?|author(?:s)?)\s*:\s*', '', cand_text, flags=re.I).strip()
                cleaned_author_cand = sanitize_author_string(cleaned_author_cand)
                # Split multiple names delimited by bullets, middots, ampersands, or 'und'/'and'
                sub_names = re.split(r'[\u2022\u00b7&,;/]|\s+und\s+|\s+and\s+', cleaned_author_cand)
                valid_subs = [s.strip() for s in sub_names if is_person_name(s.strip())]
                if valid_subs and len(valid_subs) == len([s.strip() for s in sub_names if s.strip()]):
                    candidate_authors.append((", ".join(valid_subs), cand_sz, p_no))
                elif is_person_name(cleaned_author_cand):
                    candidate_authors.append((cleaned_author_cand, cand_sz, p_no))

        except Exception:
            pass

    # Select best title from visual scan if not found via metadata (visual font hierarchy is master)
    best_title_page = -1
    if not found_title and candidate_titles_by_size:
        candidate_titles_by_size.sort(key=lambda x: (x[1], -x[2]), reverse=True)
        found_title = candidate_titles_by_size[0][0]
        best_title_page = candidate_titles_by_size[0][2]

    # Imprint fallback for title
    if not found_title and imprint_title:
        found_title = imprint_title

    # Select author from visual scan if not found via metadata
    if not found_author and candidate_authors:
        # Filter candidate authors that match title
        valid_authors = [
            a for a in candidate_authors
            if not found_title or a[0].lower() not in found_title.lower()
        ]
        if valid_authors:
            # Prefer author appearing on the same page as the detected title
            same_page_authors = [a for a in valid_authors if a[2] == best_title_page]
            if same_page_authors:
                same_page_authors.sort(key=lambda x: x[1], reverse=True)
                found_author = same_page_authors[0][0]
            else:
                valid_authors.sort(key=lambda x: x[1], reverse=True)
                found_author = valid_authors[0][0]

    if not found_author and imprint_author:
        found_author = imprint_author

    # Step 3: Bookmarks / TOC Fallback if title still not found
    if not found_title:
        try:
            toc = doc.get_toc()
            if toc:
                for lvl, t, p in toc[:8]:
                    clean_t = t.strip('\x00 \t\r\n')
                    if clean_t and not is_generic_section(clean_t):
                        # Reject plain standalone chapter headings or page markers
                        if 4 <= len(clean_t) <= 85 and not re.search(r'^\d+\.?\s*$', clean_t):
                            clean_t = re.sub(r'^\[.*?\]\s*;\s*', '', clean_t).strip()
                            found_title = clean_t
                            break
        except Exception:
            pass

    return found_title, found_author


def _extract_with_fitz(file_path: str) -> Optional[str]:
    """C-accelerated PDF parser using PyMuPDF (fitz).
    Optimized for cloud-streamed drives (Google Drive / OneDrive):
    Reads only metadata and page 0, early-exiting immediately to prevent downloading the full book.
    """
    with _PDF_IO_SEMAPHORE:
        doc = None
        try:
            doc = fitz.open(file_path)
            extracted_chunks: List[str] = []
            total_pages = len(doc)
            if total_pages == 0:
                return None

            # 1. Embedded PDF Metadata (with strict junk filter & visual fallback)
            meta_items = []
            meta = doc.metadata or {}
            raw_title = str(meta.get("title") or "").replace('\x00', '').strip()
            raw_author = str(meta.get("author") or "").replace('\x00', '').strip()
            if raw_author:
                raw_author = sanitize_author_string(raw_author)
                if raw_author.lower() in ('sjoerg', 'admin', 'user', 'author', 'scan', 'root', 'unknown', 'alin.cason', 'fk'):
                    raw_author = ""

            is_junk_title = (
                not raw_title
                or len(raw_title) < 4
                or bool(re.search(r'\.(?:indd|indb|qxd|qxp|doc|docx|tex|rtf|pdf|pmd)$', raw_title, re.IGNORECASE))
                or bool(re.match(r'^(?:97[89]\d{10}|\d{9}[\dX]|\d{10,13})$', raw_title))
                or any(j in raw_title.lower() for j in [
                    "titelei", "frontmatter", "cover", "impressum", "unbenannt", "untitled",
                    "microsoft word", "adobe indesign", "quarkxpress", "satz", "druck", "layout"
                ])
                or bool(re.match(r'^[A-Z0-9_\-]{6,20}$', raw_title))
                or bool(re.match(r'^(?:\+?\d+_|pub_|cr_|mb_|book_)[0-9a-z_]+', raw_title, re.IGNORECASE))
            )

            vis_title, vis_author = None, None
            if is_junk_title or not raw_author:
                vis_title, vis_author = extract_visual_title_and_author(doc)

            final_title = raw_title if not is_junk_title else (vis_title or "")
            final_author = raw_author or vis_author or ""

            if final_title:
                meta_items.append(f"Titel: {final_title}")
            if final_author:
                meta_items.append(f"Autor: {final_author}")
            if meta.get("subject"):
                meta_items.append(f"Subject: {meta['subject']}")
            if meta.get("keywords"):
                meta_items.append(f"Keywords: {meta['keywords']}")

            if meta_items:
                extracted_chunks.append("--- METADATEN ---\n" + "\n".join(meta_items))

            # 2. Fast scan of up to 5 pages for title, author, and ISBN/DOI
            max_pages = min(5, total_pages)
            for page_idx in range(max_pages):
                try:
                    p_text = doc[page_idx].get_text("text").replace('\x00', '').strip()
                    if p_text:
                        extracted_chunks.append(f"[Seite {page_idx + 1}]\n{p_text[:1200]}")
                        # Early-exit immediately if ISBN or DOI is found
                        has_isbn = bool(re.search(r'(?:ISBN(?:-1[03])?:?\s*)(97[89][-\s0-9]{10,20}|[0-9X-]{10,17})', p_text, re.IGNORECASE))
                        has_doi = bool(re.search(r'10\.\d{4,9}/', p_text))
                        if has_isbn or has_doi:
                            break
                except Exception:
                    pass

            combined = "\n\n".join(extracted_chunks)
            return combined[:4000] if combined else ""
        except Exception:
            return None
        finally:
            if doc is not None:
                try:
                    doc.close()
                except Exception:
                    pass



def _extract_with_pypdf(file_path: str) -> str:
    """Pure-Python fallback parser using pypdf."""
    extracted_chunks: List[str] = []
    try:
        reader = PdfReader(file_path)
        total_pages = len(reader.pages)
        has_bookmarks = False

        # Bookmarks
        try:
            outline = reader.outline
            if outline:
                toc_titles = []
                junk = ["titelei", "frontmatter", "vorspann", "cover", "impressum", "inhaltsverzeichnis"]

                def parse_outline(items, depth=0):
                    if depth > 2 or len(toc_titles) >= 20:
                        return
                    for item in items:
                        if len(toc_titles) >= 20:
                            break
                        if isinstance(item, list):
                            parse_outline(item, depth + 1)
                        elif hasattr(item, "title") and item.title:
                            t = str(item.title).strip()
                            if t and len(t) > 2 and not any(j in t.lower() for j in junk):
                                toc_titles.append(f"- {t}")

                parse_outline(outline)
                if toc_titles:
                    has_bookmarks = True
                    extracted_chunks.append("--- INHALTSVERZEICHNIS (Kapitel) ---\n" + "\n".join(toc_titles[:15]))
        except Exception:
            pass

        # Page 1
        if total_pages > 0:
            try:
                p1_text = reader.pages[0].extract_text()
                if p1_text and p1_text.strip():
                    extracted_chunks.append(f"--- Seite 1 ---\n{p1_text.strip()[:800]}")
            except Exception:
                pass

        # TOC Scan
        if not has_bookmarks and total_pages > 1:
            toc_keywords = ["inhaltsverzeichnis", "inhalt", "contents", "table of contents"]
            pages_to_check = min(6, total_pages)
            for page_idx in range(1, pages_to_check):
                try:
                    p_text = reader.pages[page_idx].extract_text()
                    if p_text:
                        p_lower = p_text[:200].lower()
                        if any(kw in p_lower for kw in toc_keywords):
                            extracted_chunks.append(f"--- INHALT (Seite {page_idx + 1}) ---\n{p_text.strip()[:1000]}")
                            break
                        elif page_idx == 1:
                            extracted_chunks.append(f"--- Seite 2 ---\n{p_text.strip()[:600]}")
                except Exception:
                    continue

        if reader.metadata:
            meta = []
            if reader.metadata.title:
                meta.append(f"Titel: {reader.metadata.title}")
            if reader.metadata.author:
                meta.append(f"Autor: {reader.metadata.author}")
            if meta:
                extracted_chunks.insert(0, "--- METADATEN ---\n" + "\n".join(meta))

    except Exception as e:
        return f"Metadaten-Fallback ({str(e)})"

    combined = "\n\n".join(extracted_chunks)
    return combined[:3000] if combined else "Kein lesbarer Text."


def extract_pdf_preview_text(file_path: str) -> str:
    """High-speed PDF text and TOC extractor.
    Uses PyMuPDF (fitz) if installed for ultra-fast C execution (~3ms),
    falling back seamlessly to pypdf.
    """
    if _HAS_FITZ:
        res = _extract_with_fitz(file_path)
        if res is not None:
            return res or "Kein lesbarer Text."

    return _extract_with_pypdf(file_path)


def extract_publication_year(
    text: str = "",
    metadata: Optional[dict] = None,
    filename: str = "",
) -> Optional[int]:
    """Extracts the genuine publication/copyright year of a book.
    Prioritizes copyright notices, imprint edition lines, metadata timestamps, and filename cues.
    """
    import datetime
    current_year = datetime.date.today().year + 1

    # 1. Direct copyright notice (e.g. © 2021, Copyright 2018, (c) 2015, or "2025 © transcript Verlag")
    if text:
        cp_years = []
        for m in re.finditer(r'(?:[©®℗]|&copy;|\(c\)|copyright)[^\n\r]{0,160}|[^\n\r]{0,40}(?:[©®℗]|&copy;|\(c\)|copyright)', text, re.I):
            for ym in re.finditer(r'\b([12]\d{3})\b', m.group(0)):
                try:
                    y = int(ym.group(1))
                    if 1900 <= y <= current_year:
                        cp_years.append(y)
                except (ValueError, TypeError):
                    continue
        if cp_years:
            return max(cp_years)

        # 2. Edition notice with year (e.g. '4. Auflage 2020', '2., vollständig überarbeitete Auflage 2023')
        ed_years = []
        for m in re.finditer(
            r'(?:\b\d{1,2}\.?\s*(?:,\s*)?(?:[\wäöüß\-\.]+\s+){0,4}Aufl(?:age)?|\b\d{1,2}(?:st|nd|rd|th)\s+Edition|\bEdition)\s*[,.:;\-\s]*([12]\d{3})\b',
            text,
            re.I,
        ):
            try:
                y = int(m.group(1))
                if 1900 <= y <= current_year:
                    ed_years.append(y)
            except (ValueError, TypeError):
                continue
        if ed_years:
            return max(ed_years)

        # 3. Imprint keywords / Publishing houses (up to 110 chars after publisher name)
        pub_years = []
        for m in re.finditer(
            r'(?:erscheinungsjahr|veröffentlicht|gedruckt|printed|published|waxmann|halem|verlag(?:\s+gmbh)?|springer(?:\s+nature|\s+spektrum|\s+gabler|\s+vieweg|\s+fachmedien)?|hanser|pearson|wiley|thieme|de gruyter|c\.?\s*h\.?\s*beck|hogrefe|kohlhammer|nomos|utb|vahlen|vieweg|rowohlt|suhrkamp|campus|schubert|cornelsen|klett|westermann|oldenbourg|metzler|transcript|reclam|dtv|cambridge|oxford|routledge|elsevier|macmillan|münchen|berlin|heidelberg|wiesbaden|stuttgart|leipzig|frankfurt|köln|göttingen|weinheim|darmstadt|bonn)[^\n\r]{0,110}?\b([12]\d{3})\b',
            text,
            re.I,
        ):
            try:
                y = int(m.group(1))
                if 1950 <= y <= current_year:
                    pub_years.append(y)
            except (ValueError, TypeError):
                continue
        if pub_years:
            return max(pub_years)

        # 4. Preface / Imprint Date Line (e.g. "Aachen, im März 2016", "Dezember 2021")
        date_years = []
        for m in re.finditer(
            r'\b(?:Januar|Februar|März|Maerz|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember|January|February|March|May|June|July|October|December|Frühjahr|Herbst|Sommer|Winter)\s+([12]\d{3})\b',
            text,
            re.I,
        ):
            try:
                y = int(m.group(1))
                if 1960 <= y <= current_year:
                    date_years.append(y)
            except (ValueError, TypeError):
                continue
        if date_years:
            return max(date_years)

    # 4. Embedded PDF Metadata (CreationDate / ModDate)
    if metadata:
        for k in ("creationDate", "modDate", "CreationDate", "ModDate"):
            raw_val = str(metadata.get(k) or "")
            if raw_val:
                ym = re.search(r'(?:19[7-9]\d|20[0-2]\d)', raw_val)
                if ym:
                    try:
                        y = int(ym.group(0))
                        if 1970 <= y <= current_year:
                            return y
                    except (ValueError, TypeError):
                        pass

    # 5. Filename cue (e.g. "Buch_Titel (2019).pdf" or "Autor - Titel - 2021.pdf")
    if filename:
        fn_matches = re.findall(r'[\(\[\s_-](19\d{2}|20\d{2})[\)\]\s_.-]', filename)
        if fn_matches:
            try:
                y = int(fn_matches[-1])
                if 1950 <= y <= current_year:
                    return y
            except (ValueError, TypeError):
                pass

    return None


def _get_tessdata_dir() -> Optional[str]:
    """Ensures Tesseract OCR language files (deu, eng) are present in AppData.
    Downloads them silently on-demand if missing (~5MB total).
    Returns path to tessdata directory, or None if unavailable.
    """
    try:
        app_data = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Buchsortierer", "tessdata")
        os.makedirs(app_data, exist_ok=True)
        deu_path = os.path.join(app_data, "deu.traineddata")
        if not os.path.exists(deu_path):
            import urllib.request
            urllib.request.urlretrieve("https://github.com/tesseract-ocr/tessdata_fast/raw/main/deu.traineddata", deu_path)
        return app_data
    except Exception:
        return None


def _extract_printed_toc(doc) -> List[Tuple[int, str, int, int]]:
    """Heuristic fallback parser: Extracts chapters and page numbers directly from printed
    Table of Contents (Inhaltsverzeichnis) pages when no digital PDF bookmarks exist.
    Supports digital text vectors as well as pure scanned image pages via PyMuPDF OCR.
    Returns: list of (level, chapter_title, target_pdf_page_1_indexed, printed_page_number)
    """
    total_len = len(doc)
    if total_len == 0:
        return []

    # Check if the document has a digital text layer in the first 8 pages
    has_text_layer = any(len(doc[i].get_text("text").strip()) > 30 for i in range(min(8, total_len)))
    tessdata_dir = None if has_text_layer else _get_tessdata_dir()

    # In-memory OCR TextPage cache so we don't re-run OCR multiple times on the same page
    ocr_tp_cache: dict = {}

    def get_page_text_and_blocks(p_idx: int, fast_mode: bool = False) -> Tuple[str, list]:
        """Safely retrieves text and blocks, applying fast low-dpi OCR for scanned pages when locating headers."""
        page_obj = doc[p_idx]
        direct_text = page_obj.get_text("text")
        if len(direct_text.strip()) > 20 or not tessdata_dir:
            return direct_text, page_obj.get_text("blocks")
        try:
            if p_idx in ocr_tp_cache:
                tp = ocr_tp_cache[p_idx]
            else:
                dpi_val = 72 if fast_mode else 150
                tp = page_obj.get_textpage_ocr(tessdata=tessdata_dir, language="eng+deu", dpi=dpi_val)
                if not fast_mode:
                    ocr_tp_cache[p_idx] = tp
            ocr_text = page_obj.get_text("text", textpage=tp)
            ocr_blocks = page_obj.get_text("blocks", textpage=tp)
            return ocr_text, ocr_blocks
        except Exception:
            return direct_text, page_obj.get_text("blocks")

    # 1. Locate start of printed table of contents:
    # Pass 1: Explicit TOC header in front-matter (prevents "How to use this book" numbered pages from hijacking)
    toc_pages = []
    sequential_fallback_page = None
    max_scan_front = min(25 if has_text_layer else 12, total_len)
    for p_no in range(max_scan_front):
        try:
            matched = False
            txt, blocks = get_page_text_and_blocks(p_no, fast_mode=True)
            lines = [l.strip() for l in txt.splitlines() if l.strip()]
            for l in lines[:10]:
                low = l.lower().strip(': .–-')
                if low in ["inhaltsverzeichnis", "inhaltsübersicht", "inhalt", "contents", "table of contents"]:
                    toc_pages.append(p_no)
                    matched = True
                    break
                if re.match(r'^(?:inhaltsverzeichnis|inhaltsübersicht|table of contents)\b', low) and len(low) <= 40:
                    toc_pages.append(p_no)
                    matched = True
                    break

            # Remember first sequential-units page only as fallback if no explicit header exists
            if not matched and sequential_fallback_page is None:
                if sum(1 for i in range(1, 8) if any(x.startswith(f"{i} ") or x.startswith(f"{i}.") or x == str(i) for x in lines[:15])) >= 3:
                    sequential_fallback_page = p_no

            # If not matched by first 10 lines, inspect blocks (e.g. Head-First / O'Reilly layout)
            if not matched:
                for b in blocks:
                    b_txt = b[4].strip()
                    low_b = b_txt.lower().strip(': .–-')
                    if low_b in ["inhaltsverzeichnis", "inhaltsübersicht", "inhalt", "contents", "table of contents"]:
                        toc_pages.append(p_no)
                        matched = True
                        break
                    if re.match(r'^(?:inhaltsverzeichnis|inhaltsübersicht|table of contents)\b', low_b) and len(low_b) <= 40:
                        toc_pages.append(p_no)
                        matched = True
                        break

            if matched:
                break
        except Exception:
            pass

    if not toc_pages and sequential_fallback_page is not None:
        toc_pages.append(sequential_fallback_page)

    # If not found in front-matter, check back-matter (e.g. Suhrkamp, French/Italian literature layout)
    if not toc_pages and total_len > 15:
        for p_no in range(total_len - 1, max(total_len - 16, 0), -1):
            try:
                matched = False
                _, blocks = get_page_text_and_blocks(p_no)
                for b in blocks:
                    b_txt = b[4].strip()
                    low_b = b_txt.lower()
                    if any(k in low_b for k in ["inhaltsverzeichnis", "inhaltsübersicht", "table of contents", "inhaltserzeichnis"]) and len(b_txt) <= 60:
                        toc_pages.append(p_no)
                        matched = True
                        break
                    if low_b in ["inhalt", "contents"]:
                        toc_pages.append(p_no)
                        matched = True
                        break
                if matched:
                    break
            except Exception:
                pass

    if not toc_pages:
        return []

    # 2. Gather contiguous TOC pages
    first_p = toc_pages[0]
    scan_range = [first_p]
    for p in range(first_p + 1, min(first_p + 20, total_len)):
        try:
            text, _ = get_page_text_and_blocks(p)
            lines_p = [l.strip() for l in text.splitlines() if l.strip()]
            header_lines = " ".join(lines_p[:4]).lower()
            is_toc_heading = any(k in header_lines for k in ["inhaltsverzeichnis", "inhaltsübersicht", "inhalt", "contents", "inhaltserzeichnis"])
            has_leaders = (
                len(re.findall(r'(?:\.{2,}|\. \. \.|\t+)\s*\d+\s*$', text, re.MULTILINE)) >= 3
                or "...." in text
                or ". . ." in text
            )
            has_unit_structure = len(re.findall(r'(?i)\b(?:unit\s+\d+|\d+\s+[A-Za-z]+|test\s+practice|appendix)\b', text)) >= 2
            has_trailing_nums = len(re.findall(r'(?:\s+[\.·_~-]*\s*|\s{2,})(\d{1,3})\s*$', text, re.MULTILINE)) >= 2

            if is_toc_heading or has_leaders or (has_unit_structure and has_trailing_nums):
                scan_range.append(p)
            else:
                break
        except Exception:
            break

    # 3. Parse entries from all gathered TOC pages
    raw_entries = []
    for p_no in scan_range:
        try:
            raw_text, _ = get_page_text_and_blocks(p_no)
            norm_text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', raw_text)
            norm_text = re.sub(r'[\u2000-\u200f\u2028-\u202f\xa0]', ' ', norm_text)
            raw_lines = [l.strip() for l in norm_text.splitlines() if l.strip()]

            # If page text has multi-column word layout (e.g. left titles, right-aligned page numbers), reconstruct lines by vertical overlap
            try:
                page_obj = doc[p_no]
                page_words = page_obj.get_text("words")
                if not page_words and tessdata_dir:
                    # Generate OCR textpage bound directly to page_obj
                    tp = page_obj.get_textpage_ocr(tessdata=tessdata_dir, language="eng+deu", dpi=150)
                    page_words = page_obj.get_text("words", textpage=tp)
                if page_words:
                    filtered_words = [w for w in page_words if w[1] >= 40 and w[3] <= page_obj.rect.height - 40]
                    
                    # Automated multi-column gutter detection (supports 1, 2, or 3 columns)
                    w_page = doc[p_no].rect.width
                    nbins = 200
                    hist = [0] * nbins
                    bin_width = w_page / nbins
                    for w in filtered_words:
                        b0 = max(0, min(nbins - 1, int(w[0] / bin_width)))
                        b1 = max(0, min(nbins - 1, int(w[2] / bin_width)))
                        for b in range(b0, b1 + 1):
                            hist[b] += 1

                    # Check for 3-column layout (gutters around 28-42% and 58-72%)
                    c1_valleys = [b for b in range(int(nbins * 0.28), int(nbins * 0.42)) if hist[b] <= 1]
                    c2_valleys = [b for b in range(int(nbins * 0.58), int(nbins * 0.72)) if hist[b] <= 1]
                    column_word_sets = []

                    if c1_valleys and c2_valleys:
                        g1 = (sum(c1_valleys) / len(c1_valleys)) * bin_width
                        g2 = (sum(c2_valleys) / len(c2_valleys)) * bin_width
                        col1 = [w for w in filtered_words if w[2] <= g1]
                        col2 = [w for w in filtered_words if w[0] >= g1 and w[2] <= g2]
                        col3 = [w for w in filtered_words if w[0] >= g2]
                        if len(col1) >= 8 and len(col2) >= 8 and len(col3) >= 8:
                            column_word_sets = [col1, col2, col3]

                    # Check for 2-column layout if not 3 columns
                    if not column_word_sets:
                        center_valleys = [b for b in range(int(nbins * 0.35), int(nbins * 0.65)) if hist[b] <= 1]
                        if center_valleys:
                            split_x = (sum(center_valleys) / len(center_valleys)) * bin_width
                            left_w = [w for w in filtered_words if w[2] <= split_x]
                            right_w = [w for w in filtered_words if w[0] >= split_x]
                            if len(left_w) >= 5 and len(right_w) >= 5:
                                column_word_sets = [left_w, right_w]

                    if not column_word_sets:
                        column_word_sets = [filtered_words]

                    reconstructed = []
                    for cwords in column_word_sets:
                        rows = []
                        for w in sorted(cwords, key=lambda x: (x[1], x[0])):
                            matched_row = None
                            for r in rows:
                                y_top = max(r["y0"], w[1])
                                y_bot = min(r["y1"], w[3])
                                if y_bot > y_top:
                                    overlap = y_bot - y_top
                                    if (w[3] - w[1]) > 0 and (overlap / (w[3] - w[1])) > 0.4:
                                        matched_row = r
                                        break
                            if matched_row:
                                matched_row["words"].append(w)
                                matched_row["y0"] = min(matched_row["y0"], w[1])
                                matched_row["y1"] = max(matched_row["y1"], w[3])
                            else:
                                rows.append({"y0": w[1], "y1": w[3], "words": [w]})

                        for r in sorted(rows, key=lambda x: x["y0"]):
                            ws = sorted(r["words"], key=lambda x: x[0])
                            row_str = " ".join(w[4] for w in ws).strip()
                            if row_str:
                                reconstructed.append(row_str)

                    if len(reconstructed) >= 3 and any(re.search(r"\b(?:\d{1,4}|[ivxlcdm]+)\s*$", r, re.I) for r in reconstructed):
                        raw_lines = reconstructed
            except Exception:
                pass

            # Determine where the TOC heading actually occurs on this page
            start_idx = 0
            for idx, l in enumerate(raw_lines):
                low_l = l.lower()
                if any(k in low_l for k in ["inhaltsverzeichnis", "inhaltsübersicht", "table of contents", "inhaltserzeichnis"]) and len(l) <= 45:
                    start_idx = idx + 1
                    break
                if low_l in ["inhalt", "contents"]:
                    start_idx = idx + 1
                    break

            cleaned_lines = []
            for raw in raw_lines[start_idx:]:
                s = raw.strip()
                if not s or re.match(r'^[\.\s·]+$', s):
                    continue
                # Discard OCR image noise artifacts (e.g. isolated punctuation '- \', ' is', '| TE')
                if len(re.sub(r'[^a-zA-ZäöüÄÖÜß0-9]', '', s)) < 2:
                    continue
                if any(k in s.lower() for k in ["©", "copyright", "urheberrecht", "bereitgestellt", "powered by", "inhaltsverzeichnis", "inhaltsübersicht", "inhalt", "inhaltserzeichnis"]):
                    continue
                s_clean = re.sub(r'[\.\s·]{2,}\.?$', '', s).strip()
                if s_clean:
                    cleaned_lines.append(s_clean)

            i = 0
            while i < len(cleaned_lines):
                line = cleaned_lines[i]

                # Check if line is a unit / chapter title (e.g. '13 Modals 1' or '4 Past tenses 2' or '3 Present perfect')
                m_unit = re.match(r'^(\d{1,2})\s+([A-Za-z\s]+?)(?:\s+(\d{1,2}))?$', line.strip())
                if m_unit:
                    u_num = m_unit.group(1)
                    u_name = m_unit.group(2).strip()
                    part = f" {m_unit.group(3)}" if m_unit.group(3) else ""
                    unit_title = f"Unit {u_num}: {u_name}{part}".strip()
                    # Look ahead for page number in subsequent lines
                    p_found = None
                    for look_idx in range(i + 1, min(i + 4, len(cleaned_lines))):
                        m_next_p = re.search(r'[\s\.·_~,\-–—]+([BGO\d]{1,4})$', cleaned_lines[look_idx])
                        if m_next_p:
                            raw_val = m_next_p.group(1).upper()
                            num_str = raw_val.replace('B', '8').replace('G', '6').replace('O', '0').replace('S', '5')
                            if num_str.isdigit():
                                p_found = int(num_str)
                                break
                    if p_found is not None:
                        raw_entries.append((1, unit_title, p_found))
                    else:
                        raw_entries.append((1, unit_title, 1))
                    i += 1
                    continue

                # Pattern A: Section prefix line (e.g. 'I.', 'II.', 'Kapitel 1')
                # followed by title line followed by digit page
                if (
                    i + 2 < len(cleaned_lines)
                    and re.match(r'^(?:[IVXLCDM]+\.?|Teil\s+[IVXLCDM\d]+|Kapitel\s+\d+\.?|[A-Z]\b)$', line, re.I)
                    and cleaned_lines[i + 2].isdigit()
                    and not cleaned_lines[i + 1].isdigit()
                ):
                    prefix = f"{line}. " if line.isdigit() else f"{line} "
                    title = f"{prefix}{cleaned_lines[i + 1]}".strip()
                    p = int(cleaned_lines[i + 2])
                    raw_entries.append((1, title, p))
                    i += 3
                    continue

                # Pattern B1: Line 1 + Line 2 (multiline title) followed by standalone digit
                if (
                    i + 2 < len(cleaned_lines)
                    and cleaned_lines[i + 2].isdigit()
                    and not cleaned_lines[i + 1].isdigit()
                    and not re.match(r'^(?:[IVXLCDM]+\.?|\d+\.)', cleaned_lines[i + 1])
                ):
                    combined = f"{line} {cleaned_lines[i + 1]}".strip()
                    p = int(cleaned_lines[i + 2])
                    lvl = 2 if re.match(r'^\d+\.', combined) else 1
                    raw_entries.append((lvl, combined, p))
                    i += 3
                    continue

                # Pattern B2: Title line followed immediately by standalone digit (Arabic or Roman numeral)
                if i + 1 < len(cleaned_lines) and (cleaned_lines[i + 1].isdigit() or re.match(r'^[ivxlcdm]+$', cleaned_lines[i + 1], re.I)):
                    title = line
                    raw_p = cleaned_lines[i + 1]
                    p = int(raw_p) if raw_p.isdigit() else 1
                    lvl = 2 if re.match(r'^\d+\.', title) else 1
                    raw_entries.append((lvl, title, p))
                    i += 2
                    continue

                # Pattern C: In-line page number with dot leader cleaning
                # Matches trailing page numbers and cleans OCR dot leader noise
                m = re.search(r'[\s\.·_~,\-–—]+([BGO\d]{1,4}|[ivxlcdm]+)$', line, re.I)
                if m:
                    raw_val = m.group(1).upper()
                    num_str = raw_val.replace('B', '8').replace('G', '6').replace('O', '0').replace('S', '5')
                    p = int(num_str) if num_str.isdigit() else 1
                    raw_title = line[:m.start()].strip()
                    # Strip dot leader garbage characters (e.g. repeated n, e, s, i, m, u, o, c, dots)
                    clean_title = re.sub(r'[\.\s·_~,\-–—]+(?:[cnoesmruiawz0\.\s_~,\-–—]{4,})?$', '', raw_title, flags=re.I).strip()
                    clean_title = re.sub(r'[\.\s·_~,\-–—]+$', '', clean_title).strip()
                    if len(clean_title) >= 3 and not re.match(r'^[^\w]+$', clean_title):
                        lvl = 1
                        if re.match(r'^\d+\.\d+\.\d+', clean_title) or re.match(r'^(?:test practice|blickpunkt|methode)\b', clean_title, re.I):
                            lvl = 2
                        raw_entries.append((lvl, clean_title, p))
                    i += 1
                    continue

                # Pattern D: Wrapped multi-line title where next line has rest of title + page
                if i + 1 < len(cleaned_lines):
                    next_l = cleaned_lines[i + 1]
                    m2 = re.search(r'[\s\.·_~,\-–—]+(\d{1,4})$', next_l)
                    if m2 and not re.match(r'^(?:[IVXLCDM]+\.?|\d+\.)', next_l):
                        raw_next_title = next_l[:m2.start()].strip()
                        clean_next_title = re.sub(r'[\.\s·_~,\-–—]+$', '', raw_next_title).strip()
                        combined_title = f"{line} {clean_next_title}".strip()
                        p = int(m2.group(1))
                        lvl = 2 if re.match(r'^\d+\.', combined_title) else 1
                        raw_entries.append((lvl, combined_title, p))
                        i += 2
                        continue

                i += 1
        except Exception:
            pass

    if not raw_entries:
        return []

    # 3b. Monotonicity and OCR digit flip filter
    # Consecutive TOC page numbers are strictly non-decreasing. Fix OCR misreads like 33 between 52 and 54 -> 53
    filtered_entries = []
    prev_valid_p = 1
    for lvl, title, p in raw_entries:
        if p < prev_valid_p and (prev_valid_p - p) > 5 and (prev_valid_p - p) <= 40:
            tens = prev_valid_p // 10
            cand = tens * 10 + (p % 10)
            if cand >= prev_valid_p:
                p = cand
        if p >= prev_valid_p:
            prev_valid_p = p
        filtered_entries.append((lvl, title, p))
    raw_entries = filtered_entries

    # 4. Intelligently detect page offset between printed page numbers and PDF physical page index
    detected_offsets = []

    # Check electronic bookmark filenames if available (e.g. '1.jpg' -> physical page 14 means offset = 13)
    try:
        raw_toc = doc.get_toc()
        for lvl, name, p in raw_toc:
            clean = re.sub(r'\.(?:jpg|jpeg|png|tif|tiff|pdf|bmp|webp)$', '', str(name).strip(), flags=re.I)
            if clean.isdigit() and p > 0:
                val = int(clean)
                cand = p - val
                if 0 <= cand <= 45:
                    detected_offsets.append(cand)
    except Exception:
        pass

    # Header/footer check across first 12 pages for printed page numbers
    if not detected_offsets:
        for pdf_idx in range(min(12, total_len)):
            try:
                page_obj = doc[pdf_idx]
                lines = [l.strip() for l in page_obj.get_text("text").splitlines() if l.strip()]
                header_footer = lines[:2] + lines[-2:]
                for line in header_footer:
                    if line.isdigit():
                        p_val = int(line)
                        if 1 <= p_val <= total_len:
                            cand = (pdf_idx + 1) - p_val
                            if 0 <= cand <= 35:
                                detected_offsets.append(cand)
            except Exception:
                pass

    offset = 0
    if detected_offsets:
        from collections import Counter
        offset = Counter(detected_offsets).most_common(1)[0][0]

    adjusted_entries = []
    for lvl, title, printed_p in raw_entries:
        target_pdf_page = min(total_len, max(1, printed_p + offset))
        adjusted_entries.append((lvl, title, target_pdf_page, printed_p))

    return adjusted_entries


_TOC_CACHE: dict = {}


def _is_toc_pages_broken(entries: List[Tuple]) -> bool:
    """Detects broken publisher bookmarks where most entries point to the same page (e.g. S. 1)."""
    if len(entries) < 4:
        return False
    page_counts: dict = {}
    for e in entries:
        p = int(e[2]) if len(e) >= 3 else 0
        page_counts[p] = page_counts.get(p, 0) + 1
    max_same = max(page_counts.values()) if page_counts else 0
    return (max_same / len(entries)) >= 0.5


def _repair_toc_pages_by_title_scan(doc, entries: List[Tuple]) -> List[Tuple]:
    """Resolves real 1-indexed PDF pages for TOC entries with broken page numbers via monotonic title scan."""
    total_pages = len(doc)
    if total_pages == 0 or not entries:
        return entries

    # Pre-normalize page texts once (skipping images, fast C text extraction)
    page_texts: List[str] = []
    for p_idx in range(total_pages):
        try:
            raw = doc[p_idx].get_text("text")
            page_texts.append(re.sub(r'\s+', ' ', raw).lower())
        except Exception:
            page_texts.append("")

    # Skip front TOC pages (first ~12 pages) when searching for body chapters if possible
    min_body_idx = min(2, total_pages - 1)
    repaired: List[Tuple] = []
    search_start = min_body_idx

    for lvl, title, orig_p, orig_printed in entries:
        norm_title = re.sub(r'\s+', ' ', title).strip().lower()
        # Strip leading chapter numbers like "1.2 " for cleaner matching
        core_title = re.sub(r'^(?:kapitel\s+)?[0-9ivxlcdm]+(?:[\.\-][0-9]+)*\.?\s+', '', norm_title).strip()
        needle = (core_title if len(core_title) >= 6 else norm_title)[:45].strip()

        found_p = None
        if len(needle) >= 5:
            # 1. Monotonic forward scan from previous chapter's page
            for p_idx in range(search_start, total_pages):
                if needle in page_texts[p_idx]:
                    # Avoid matching the printed TOC page itself if a later occurrence exists
                    if p_idx < min(15, total_pages) and p_idx + 1 < total_pages:
                        later = next((q for q in range(max(p_idx + 1, 10), total_pages) if needle in page_texts[q]), None)
                        if later is not None:
                            found_p = later + 1
                            search_start = later
                            break
                    found_p = p_idx + 1
                    search_start = p_idx
                    break

        final_p = found_p if found_p is not None else orig_p
        repaired.append((lvl, title, final_p, final_p))

    return repaired


def extract_pdf_toc(file_path: str, force_rescan: bool = False) -> List[Tuple]:
    """Extracts chapter titles, nesting levels, and destination page numbers from PDF.
    1. Checks persistent DB override and in-memory cache unless force_rescan=True.
    2. Reads electronic bookmarks (doc.get_toc()), rejecting dummy or broken (all-page-1) sets.
    3. On force_rescan or broken bookmarks, parses printed TOC and/or repairs page numbers via title scan.
    Returns list of (level, chapter_title, target_page_1_indexed, printed_page_number_optional).
    """
    if not os.path.exists(file_path):
        return []

    norm_path = os.path.abspath(file_path)
    if not force_rescan:
        if norm_path in _TOC_CACHE:
            return _TOC_CACHE[norm_path]
        try:
            from core.library_db import get_book_toc_override
            override = get_book_toc_override(file_path)
            if override:
                _TOC_CACHE[norm_path] = override
                return override
        except Exception:
            pass

    results: List[Tuple] = []
    try:
        if _HAS_FITZ:
            import fitz
            doc = fitz.open(file_path)
            raw_toc = doc.get_toc()

            # Filter dummy/raw-file bookmarks (e.g. '00.pdf', '148.jpg', 'page 1')
            junk_bm_pattern = re.compile(
                r'^(?:\d+\.(?:jpg|jpeg|png|tif|tiff|pdf|bmp|webp)|[ivxlcdm]+\.(?:jpg|jpeg|png|pdf)|\d+|page\s*\d+)$',
                re.I
            )
            valid_toc = []
            if raw_toc:
                for item in raw_toc:
                    t = str(item[1]).strip()
                    if not junk_bm_pattern.match(t):
                        valid_toc.append(item)

                # Reject entire electronic bookmark set if it is predominantly dummy scan filenames
                if len(valid_toc) < 3 or (len(valid_toc) / len(raw_toc)) < 0.35:
                    valid_toc = []

            parsed_electronic: List[Tuple] = []
            if valid_toc:
                for item in valid_toc:
                    try:
                        lvl = int(item[0])
                        t = str(item[1]).strip()
                        p = int(item[2])
                        if t and p > 0:
                            t = re.sub(r'[\r\n\t]+', ' ', t).strip()
                            parsed_electronic.append((lvl, t, p, p))
                    except Exception:
                        continue

            electronic_broken = _is_toc_pages_broken(parsed_electronic)

            if not force_rescan and parsed_electronic and not electronic_broken:
                results = parsed_electronic
            else:
                # Try printed TOC first
                printed = _extract_printed_toc(doc)
                if printed and len(printed) >= 3 and not _is_toc_pages_broken(printed):
                    results = printed
                elif parsed_electronic:
                    # Keep good bookmark titles and resolve their real page numbers by scanning the PDF
                    results = _repair_toc_pages_by_title_scan(doc, parsed_electronic)
                else:
                    results = printed or parsed_electronic

            doc.close()
    except Exception:
        pass

    _TOC_CACHE[norm_path] = results
    if force_rescan and results:
        try:
            from core.library_db import save_book_toc_override
            save_book_toc_override(file_path, results)
        except Exception:
            pass
    return results


