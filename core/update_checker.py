"""GitHub Release & Auto-Updater Checker for Campus-Bibliothek.
Polls GitHub Releases API for Florian306/Campus-Bibliothek to detect new versions.
"""

import json
import ssl
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from core.error_handler import humanize_error

GITHUB_REPO = "Florian306/Campus-Bibliothek"
CURRENT_VERSION = "2.7.24"

FALLBACK_CHANGELOG: List[Dict[str, str]] = [
    {
        "version": "2.7.24",
        "date": "Aktuell",
        "title": "Neu: Inhaltsverzeichnis neu scannen & fehlerhafte Seitenzahlen reparieren",
        "notes": "• Erkennt defekte PDF-Lesezeichen (z. B. alle Kapitel auf S. 1) automatisch und ermittelt echte Seitenzahlen per gedrucktem TOC oder Titel-Scan\n• Neuer '🔄 Neu scannen'-Button im Quick-Look mit dauerhafter Speicherung in SQLite (gilt automatisch auch für PDF-Reader & Seiten-Extrahieren)",
    },
    {
        "version": "2.7.23",
        "date": "Aktuell",
        "title": "Neu: Extrahierte Studienbrief-Kapitel direkt in Modulen/Ordnern anzeigen",
        "notes": "• Beim Extrahieren aus einem Studienbrief ist 'In Studienbriefe & Skripte anzeigen' jetzt standardmäßig aktiv\n• Neues Ziel-Ordner-Dropdown im Extrahieren-Dialog (z. B. '3A / LE1 / Kap 1'), sodass extrahierte Kapitel sofort im gewünschten Modul/Ordner erscheinen",
    },
    {
        "version": "2.7.22",
        "date": "Aktuell",
        "title": "Neu: Mehrfachauswahl im Seiten-Extrahieren-Dialog (getrennte PDFs)",
        "notes": "• Im Inhaltsverzeichnis (TOC) lassen sich jetzt per Strg- oder Shift-Klick mehrere Kapitel gleichzeitig markieren\n• Jedes markierte Kapitel wird automatisch als eigene, getrennte PDF im gewählten Zielordner gespeichert (inkl. optionalem Anheften ans Buch / Schreibtisch)",
    },
    {
        "version": "2.7.21",
        "date": "Aktuell",
        "title": "Fix: Modul- & Ordner-Baumansicht in Studienbriefen",
        "notes": "• Korrigiert den DB-Verbindungsaufruf (get_db_connection / _db_write_lock) in den study_folders-Funktionen, sodass angelegte Module und Ordner sofort in der Seitenleiste erscheinen",
    },
    {
        "version": "2.7.20",
        "date": "Aktuell",
        "title": "Neu: Module & verschachtelte Ordner für Studienbriefe & Skripte",
        "notes": "• Neue Modul- & Ordner-Seitenleiste in 'Studienbriefe & Vorlesungsskripte' zum Anlegen von Modulen (z. B. Modul 3A) und beliebig verschachtelten Unterordnern\n• Studienbriefe lassen sich einzeln oder per Mehrfachauswahl per Rechtsklick in Module/Ordner verschieben und direkt danach filtern",
    },
    {
        "version": "2.7.19",
        "date": "Aktuell",
        "title": "Fix: Inhaltsverzeichnis-Erkennung bei Schul- & Lehrbüchern",
        "notes": "• Priorisiert explizite 'Inhaltsverzeichnis'-Überschriften vor nummerierten 'Aufbau des Buches'-Seiten (1, 2, 3, 4), sodass keine Beispielseiten mehr als Inhaltsverzeichnis eingelesen werden",
    },
    {
        "version": "2.7.18",
        "date": "Aktuell",
        "title": "Fix: Endlos-Hänger bei ISBN-Regex (Catastrophic Backtracking) behoben",
        "notes": "• Ersetzt exponentielle ISBN-Regex in extract_isbns durch lineare O(n)-Patterns, die bei langen Zahlenketten/Barcodes in PDFs nicht mehr einfrieren",
    },
    {
        "version": "2.7.17",
        "date": "Aktuell",
        "title": "Fix: Blitzschnelles Lesen von gescannten PDFs (kein Bild-Decode mehr)",
        "notes": "• Deaktiviert das unnötige Dekodieren kompletter Scan-Seitenbilder in get_text('dict', flags=0) und überspringt textlose Scan-Seiten sofort\n• Reduziert den Frontmatter-Scan von 16 auf 8 Seiten",
    },
    {
        "version": "2.7.16",
        "date": "Aktuell",
        "title": "Fix: Hänger bei gescannten PDFs im Posteingang behoben",
        "notes": "• Verhindert langsamen pypdf-Fallback bei gescannten PDFs ohne Textlayer (bleibt nicht mehr bei 'Lese PDF...' hängen)\n• Vermeidet doppeltes Öffnen der PDF während der Posteingang-Analyse",
    },
    {
        "version": "2.7.15",
        "date": "Aktuell",
        "title": "Fix: Live-Fortschrittsanzeige im Posteingang",
        "notes": "• Behebt einen Attributfehler in der Status-Aktualisierung (self._items), sodass die Live-Schritte (📖 Lese PDF..., 🏛️ Prüfe ISBN..., 🏷️ Fachbereich...) jetzt zuverlässig im Badge angezeigt werden",
    },
    {
        "version": "2.7.14",
        "date": "Aktuell",
        "title": "Posteingang: Live-Fortschrittsanzeige bei der Buchanalyse",
        "notes": "• Zeigt während der Analyse direkt im Status-Badge an, welcher Schritt gerade läuft (📖 Lese PDF... → 🏛️ Prüfe ISBN... → 🏷️ Fachbereich...)",
    },
    {
        "version": "2.7.13",
        "date": "Aktuell",
        "title": "Performance-Boost: Bis zu 3x schnellere Posteingang-Analyse",
        "notes": "• Reduziert sequenzielle ISBN-Netzwerkabfragen von bis zu 6 auf maximal 2 Treffer und vermeidet doppelte Katalog-Lookups\n• Beschleunigt den Frontmatter-Scan auf die ersten 8 Seiten (spart Ladezeit bei großen PDFs)",
    },
    {
        "version": "2.7.12",
        "date": "Aktuell",
        "title": "Fix: Inhaltsverzeichnis beim Seiten-Extrahieren (Dict/Tuple-Format)",
        "notes": "• Normalisiert TOC-Einträge (Dicts und Tupel) im Seiten-Extrahieren-Dialog, sodass alle Kapitel aus dem Inhaltsverzeichnis zuverlässig angezeigt werden",
    },
    {
        "version": "2.7.11",
        "date": "Aktuell",
        "title": "Hotfix: PDF-Reader Laden repariert (_retain_worker Import)",
        "notes": "• Importiert das ausgelagerte _retain_worker wieder in pdf_reader_dialog.py – Bücher laden und öffnen jetzt wieder sofort",
    },
    {
        "version": "2.7.10",
        "date": "Aktuell",
        "title": "Hotfix: Fachbereich & Metadaten speichern im Katalog repariert",
        "notes": "• Behebt den SQLite-Fehler (books hat keine category-Spalte, Kategorien liegen in book_categories) und löscht die alte Buchkarte sauber beim Neu-Rendern",
    },
    {
        "version": "2.7.9",
        "date": "Aktuell",
        "title": "Hotfix: PDF-Reader 8%-Ladehänger endgültig behoben",
        "notes": "• Entfernt den vorzeitigen isVisible()-Abbruch in _on_stream_file_ready, durch den schnell geladene PDFs bei 8% stehen blieben",
    },
    {
        "version": "2.7.8",
        "date": "Aktuell",
        "title": "Hotfix: Kalender-Termine wieder sichtbar (item statt card)",
        "notes": "• Behebt den NameError (card -> item) in der Heute-Terminkarte, sodass alle Kalendertermine wieder vollständig angezeigt werden",
    },
    {
        "version": "2.7.7",
        "date": "Aktuell",
        "title": "Reader-Upgrade: Sofort-Öffnen, Edge-Fallback & Markierungs-Fix",
        "notes": "• Markierungs-Fix: Behebt den Methodennamen in PdfSelectionOverlay (_pdf_polys_to_viewport), sodass Textmarkierungen im Reader wieder sauber blau gezeichnet werden\n• Sofort-Öffnen: Kleinere lokale PDFs (< 25 MB) öffnen direkt ohne Lade-Overlay\n• Edge-Fallback: Bei Ladefehlern wird direkt angeboten, das PDF in Edge zu öffnen",
    },
    {
        "version": "2.7.6",
        "date": "Aktuell",
        "title": "Hotfix: PDF-Reader Laden repariert (fehlende Worker-Imports)",
        "notes": "• Behebt fehlende Imports (resolve_and_heal_book_path, academic_dictionary) in ui/qt/reader/workers.py, durch die Bücher bei 8% hängen blieben",
    },
    {
        "version": "2.7.5",
        "date": "Aktuell",
        "title": "Hotfix: Kalender-Termine wieder sichtbar",
        "notes": "• Behebt einen QFont-Typfehler (10.5 -> 11) in der Heute-Terminkarte, durch den der Kalender leer blieb",
    },
    {
        "version": "2.7.4",
        "date": "Aktuell",
        "title": "Kalender-Design & Architektur-Cleanup",
        "notes": "• Kalender-Highlight: Heutige Termine stechen mit sanftem Glow und Akzent-Rahmen sofort hervor; Countdown-Texte wirken ruhiger ohne harte Rahmen\n• Modularisierung & Cleanup: Legacy-Tkinter-Reste entfernt und Reader-Worker sowie DB-Connection sauber in Unterordner ausgelagert",
    },
    {
        "version": "2.7.3",
        "date": "Aktuell",
        "title": "Bereinigung: LLM-/Ollama- & Gemini-Module entfernt",
        "notes": "• Entfernt die ungenutzten LLM-Module (gemini_client, ollama_client, tutor_engine, summary_generator) sauber ohne Funktionsverlust für PDF-Reader, Katalog oder Posteingang",
    },
    {
        "version": "2.7.2",
        "date": "Aktuell",
        "title": "Merge-Studio Cleanup: Keine kryptischen UUID-Dateinamen mehr",
        "notes": "• Blendet lange UUID-Hash-Dateinamen im PDF-Merge-Studio aus und zeigt stattdessen sauber 'Kapitel-PDF' + erkannten Seitenbereich",
    },
    {
        "version": "2.7.1",
        "date": "Aktuell",
        "title": "Hotfix: PDF-Merge-Studio Öffnen repariert",
        "notes": "• Behebt einen ImportError (get_inbox_queue), durch den sich das PDF-Merge-Studio nach v2.7.0 nicht öffnete",
    },
    {
        "version": "2.7.0",
        "date": "Aktuell",
        "title": "PDF-Merge-Studio 2.0: Posteingang-Titel, Seitenzahl-Sortierung & Lücken-Warner",
        "notes": "• Übernimmt im Posteingang analysierte Kapitel-Titel, Autoren und Fachbereiche direkt ins Merge-Studio\n• Liest gedruckte Start-/Endseiten pro Kapitel aus und sortiert zuverlässig nach Rolle, Seitenzahl und Kapitelnummer\n• Lücken- & Reihenfolge-Warner (⚠️) direkt in der Tabelle vor dem Zusammenführen",
    },
    {
        "version": "2.6.19",
        "date": "Aktuell",
        "title": "Fix: Erzwungener Seitenerhalt beim Wechsel zwischen Einzelseite & Fortlaufend",
        "notes": "• Verhindert QtPdfs No-Op-Verhalten beim Seitensprung nach dem MultiPage-Reflow, sodass man immer exakt auf der aktuellen Seite bleibt",
    },
    {
        "version": "2.6.18",
        "date": "Aktuell",
        "title": "Fix: Zuverlässiger Seitenerhalt nach MultiPage-Reflow",
        "notes": "• Zusätzlicher 500ms-Sprung nach dem MultiPage-Reflow verhindert auch bei sehr großen Büchern den Rücksprung auf Seite 1",
    },
    {
        "version": "2.6.17",
        "date": "Aktuell",
        "title": "Fix: Exakter Seitenerhalt beim Scrollmodus-Wechsel über rangeChanged",
        "notes": "• Wartet beim Umschalten zwischen Einzelseite & Fortlaufend exakt auf das rangeChanged-Signal der Scrollbar, sodass auch bei großen Büchern kein Rücksprung auf Seite 1 mehr passiert",
    },
    {
        "version": "2.6.16",
        "date": "Aktuell",
        "title": "Fix: Fachbereich ändern im Posteingang & Katalog",
        "notes": "• Katalog-Fix: Aktualisiert is_primary und die gecachte Buchkarte beim Ändern des Fachbereichs sofort\n• Posteingang-Fix: Speichert jede Dropdown-Auswahl beim Fachbereich unmittelbar",
    },
    {
        "version": "2.6.15",
        "date": "Aktuell",
        "title": "Fix: Seitenerhalt beim Wechsel zwischen Einzelseite & Fortlaufend",
        "notes": "• Kein Rücksprung auf Seite 1: Merkt sich die aktuelle Seite vor dem Layout-Wechsel und springt nach dem QtPdf-Reflow exakt dorthin zurück",
    },
    {
        "version": "2.6.14",
        "date": "Aktuell",
        "title": "UI-Polish: Modernes Update-Ladedesign & cleaneres JARVIS-Briefing",
        "notes": "• Moderner Update-Dialog: Cyan-Blau-Grün Fortschrittsbalken mit Live-Geschwindigkeit (MB/s) und Restzeit\n• Cleaneres JARVIS-Briefing: Einheitliches Dark-SaaS-Design für die Gmail-Spalte und Entfernung der ungenutzten 'JARVIS fragen'-Leiste",
    },
    {
        "version": "2.6.13",
        "date": "Aktuell",
        "title": "Fix: Automatischer Neustart nach Update",
        "notes": "• Zuverlässiger Auto-Neustart: Beendet den laufenden Prozess sauber vor dem Entpacken und startet die aktualisierte App direkt im Programmverzeichnis neu",
    },
    {
        "version": "2.6.12",
        "date": "Aktuell",
        "title": "Fix: TOC-Anzeige im Extrahieren-Dialog & schlankes Patch-Update",
        "notes": "• Extrahieren-Dialog: Klappt das Inhaltsverzeichnis automatisch vollständig aus und lässt den Scan-Button bei Bedarf sichtbar\n• Schlankeres Patch-Paket: Große unveränderte C++-Bibliotheken werden im Delta-Patch übersprungen",
    },
    {
        "version": "2.6.11",
        "date": "Aktuell",
        "title": "Fix: Feste Splitter-Breite in der Volltext-Vorschau",
        "notes": "• Verhindert das Verschieben der Volltext-Vorschau beim Anklicken von Treffern durch QSizePolicy.Ignored auf beiden Splitter-Seiten",
    },
    {
        "version": "2.6.10",
        "date": "Aktuell",
        "title": "Fix: Vollständiges Inhaltsverzeichnis beim Seiten-Extrahieren",
        "notes": "• Fallback auf gedrucktes Inhaltsverzeichnis (detect_printed_toc) greift jetzt auch dann automatisch, wenn ein PDF nur 1–2 einzelne Bookmarks enthält",
    },
    {
        "version": "2.6.9",
        "date": "Aktuell",
        "title": "Volltext-Suche Performance & Design: Asynchrone Suche & aufgeräumte Akkordeons",
        "notes": "• Asynchrone FTS5-Suche im Hintergrund-Thread für flüssiges Tippen ohne UI-Ruckler\n• Schnellerer Ergebnis-Aufbau: Nur das erste Buch startet aufgeklappt, alle weiteren lassen sich einzeln oder über 'Alle aufklappen' öffnen",
    },
    {
        "version": "2.6.8",
        "date": "Aktuell",
        "title": "Fix: Metadaten-Bearbeiten-Dialog im Katalog",
        "notes": "• Behebt einen Fehler in 'Titel, Autor & Fachbereich bearbeiten...', sodass sich der Bearbeiten-Dialog im Katalog sofort öffnet",
    },
    {
        "version": "2.6.7",
        "date": "Aktuell",
        "title": "Reader-Performance: Schnelleres Öffnen & Modus-Umschalten",
        "notes": "• Schnelleres Umschalten zwischen Einzelseite und fortlaufendem Scrollen ohne Mehrfach-Rendern\n• Sofortiger Dokument-Start ohne künstliche 40 ms Verzögerung",
    },
    {
        "version": "2.6.6",
        "date": "Aktuell",
        "title": "Performance-Boost: Sofortige Tab-Wechsel ohne Neuladen",
        "notes": "• Smart-Dirty-Tracking im Hauptfenster: Tabs laden Daten nur noch beim ersten Öffnen oder nach echten Änderungen, wodurch alle weiteren Tab-Wechsel in 0 ms erfolgen",
    },
    {
        "version": "2.6.5",
        "date": "Aktuell",
        "title": "Reader-Tabs Fix: Sauberes Minimieren ohne MDI-Titelleisten",
        "notes": "• Minimieren-Fix: Versteckt das Reader-Fenster sauber über die Offene-Bücher-Tab-Leiste statt überlappender Windows-MDI-Leisten unten links",
    },
    {
        "version": "2.6.4",
        "date": "Aktuell",
        "title": "Reader-Bereinigung: KI-Erklärer entfernt",
        "notes": "• Entfernt den KI-Erklärer aus dem PDF-Reader-Seitenpanel und dem Rechtsklick-Kontextmenü",
    },
    {
        "version": "2.6.3",
        "date": "Aktuell",
        "title": "Reader-Tabs: Bücher minimieren & Offene-Bücher-Leiste",
        "notes": "• Minimieren-Button (—) im PDF-Reader\n• Offene-Bücher-Leiste im Hauptfenster: Zeigt alle geöffneten Bücher als klickbare Tabs zum schnellen Wechseln & Schließen",
    },
    {
        "version": "2.6.2",
        "date": "Aktuell",
        "title": "Reader-Fix: Automatischer Frontmatter-Seiten-Offset fürs Inhaltsverzeichnis",
        "notes": "• Präzise Kapitel-Sprünge: Erkennt automatisch den Seitenversatz zwischen gedruckten Buchseiten und PDF-Seiten (Vorwort/Titelei), sodass das Inhaltsverzeichnis immer exakt auf die richtige Seite springt",
    },
    {
        "version": "2.6.1",
        "date": "Aktuell",
        "title": "Lektorat 2.0: Auto-Fix, Silbentrennung, Live-Check & Kontext-Wiederholungen",
        "notes": "• Fehler-Wort-Badge direkt auf jeder Befund-Karte + Trefferzähler auf den Filter-Pills\n• 🧹 Silbentrennung: Entfernt PDF-Copy-Paste-Trennstriche (z.B. Deutsch-land → Deutschland) per Klick\n• ⚡ Auto-Fix: Wendet alle eindeutigen Rechtschreib- & Kommakorrekturen auf einmal an\n• Sauberes Einfügen & Live-Prüfung (650 ms) + Erkennung von Wortwiederholungen im nahen Kontext",
    },
    {
        "version": "2.6.0",
        "date": "Aktuell",
        "title": "Neu: Lektorat & Textprüfung (Grammatik, Komma, Rechtschreibung & Stil)",
        "notes": "• Neuer Tab 'Lektorat & Textprüfung' (100% ohne KI)\n• Inline-Unterstreichungen (Rot = Rechtschreibung, Blau = Komma & Grammatik, Gelb = Stil) mit 1-Klick-Korrektur\n• Offline-Regel-Engine (Kommas, Typografie, Schachtelsätze, Füllwörter, Passiv) + optionale LanguageTool-Prüfung (de-DE)\n• Lesbarkeits-Analyse (Flesch-Index, Ø Satzlänge) sowie .txt/.docx-Dateiimport",
    },
    {
        "version": "2.5.17",
        "date": "Aktuell",
        "title": "Katalog: Titel, Autor & Fachbereich per Rechtsklick bearbeiten",
        "notes": "• Rechtsklick-Bearbeitung im Katalog: Titel, Autor und Fachbereich lassen sich jetzt direkt über '✏️ Titel, Autor & Fachbereich bearbeiten...' im Kontextmenü anpassen",
    },
    {
        "version": "2.5.16",
        "date": "Aktuell",
        "title": "Fix: Schwebende Empty-State-Box im Katalog & dunkler Mail-Start",
        "notes": "• Katalog-Fix: Bereinigt das Empty-State-Widget sauber beim Nachladen der Bücher, sodass 'Keine Bücher gefunden' nicht mehr über dem Regal schwebt\n• Mail-Fix: Verhindert das weiße Aufblitzen beim allerersten Öffnen einer Mail durch dunklen QWebEngineView-Hintergrund",
    },
    {
        "version": "2.5.15",
        "date": "Aktuell",
        "title": "Performance-Boost: Schnellerer Start & Lazy-WebEngine",
        "notes": "• Schnellerer App-Start: QtWebEngine wird nicht mehr beim Start vorgewärmt, sondern erst beim Öffnen der Fach-Websuche geladen",
    },
    {
        "version": "2.5.14",
        "date": "Aktuell",
        "title": "Performance-Fix: ~0% Idle-CPU-Last & niedriger Stromverbrauch",
        "notes": "• Behebt einen 60-FPS-Animations-Timer im Splash-Screen, der nach dem Start unsichtbar im Hintergrund weiterlief und unnötig CPU/Strom verbrauchte",
    },
    {
        "version": "2.5.13",
        "date": "Aktuell",
        "title": "PDF-Reader: Augenschonendes Abdunklungs-Overlay im Nachtmodus",
        "notes": "• Zuverlässiges Dimming im 🌙-Modus: Grelle weiße PDF-Seiten werden über ein transparentes Overlay angenehm abgedunkelt, ohne Bilder zu invertieren",
    },
    {
        "version": "2.5.12",
        "date": "Aktuell",
        "title": "Studienbriefe & Katalog: Empty-State & Direkt-Drag-and-Drop",
        "notes": "• Einladender Empty-State: Klarer Hinweis mit 'Zum Posteingang →'-Button bei noch leeren Studienbriefen oder 0 Suchtreffern\n• Direktes Drag & Drop: PDF-Dateien lassen sich direkt in den Katalog oder Studienbriefe-Tab ziehen und werden automatisch passend vorgemerkt",
    },
    {
        "version": "2.5.11",
        "date": "Aktuell",
        "title": "FTS-Index Bereinigung bei Buchlöschung & Update-Schutzschichten",
        "notes": "• Saubere Volltext-Datenbank: Beim Löschen von Büchern werden ab sofort auch alle zugehörigen Einträge aus dem Volltext-Index (FTS5) entfernt\n• Automatische Geister-Bereinigung: Verwaiste Index-Einträge früher gelöschter Bücher werden beim Start automatisch aufgeräumt\n• Update- & Build-Schutz: Import-Smoke-Test im CI sowie Integritätsprüfung von Patch-Archiven vor dem Entpacken",
    },
    {
        "version": "2.5.10",
        "date": "Aktuell",
        "title": "PDF-Reader Upgrade: Mittlere-Maustaste Panning, Darkmode-Fix & Cleaner Look",
        "notes": "• Darkmode-Fix im Reader: Kein schwarzer Bildschirm mehr – zuverlässige, augenschonende Nacht-Tönung ohne invertierte Bilder\n• Mittlere Maustaste (Panning): Gedrückt halten und ziehen verschiebt das Dokument flüssig in alle Richtungen\n• Cleaner Toolbar-Look: Kompaktere Steuerleiste mit saubereren Abständen",
    },
    {
        "version": "2.5.9",
        "date": "Aktuell",
        "title": "Fix: Reader-Darkmode HiDPI/Transform-Korrektur",
        "notes": "• Behebt das komplett schwarze Bild im Reader-Darkmode durch Verwendung von Qt.LogicalCoordinates ohne Transform-Reset",
    },
    {
        "version": "2.5.8",
        "date": "Aktuell",
        "title": "Fix: Echter Darkmode im PDF-Reader & schlanke 18 MB Delta-Updates",
        "notes": "• Echter Reader-Darkmode: Der 🌙-Button im PDF-Reader invertiert die Seiten nun sauber in Echtzeit (dunkler Hintergrund, heller Text)\n• Schlanke Delta-Updates: Das Patch-Paket enthält ab sofort nur noch die aktualisierte EXE (~18 MB statt 319 MB)",
    },
    {
        "version": "2.5.7",
        "date": "Aktuell",
        "title": "Darkmode-Bildschutz, Treffer-Zähler & Auto-Indizierung neuer Bücher",
        "notes": "• Darkmode-Bildschutz in der Vorschau: Eingebettete Fotos und Abbildungen behalten ihre Originalfarben, während Text und Hintergrund dunkel bleiben\n• Gemerkter Darkmode-Status: Die Vorschau startet automatisch in deinem zuletzt gewählten Hell-/Dunkel-Modus\n• Treffer-Zähler im Header: Zeigt direkt an, wie viele Treffer auf der aktuell angezeigten Seite liegen\n• Automatisches Hintergrund-Indizieren: Neu aus dem Posteingang einsortierte Bücher werden sofort im Hintergrund für die Volltextsuche indiziert",
    },
    {
        "version": "2.5.6",
        "date": "Aktuell",
        "title": "Volltext-Suche 2.0: Chronologische Seiten, Fit-to-Width Vorschau & Auto-Scroll",
        "notes": "• Aufsteigende Seitenzahlen: Fundstellen innerhalb jedes Buchs werden sauber nach Seitenzahl sortiert\n• Stabile Fit-to-Width Seitenvorschau: Jede Buchseite passt sich automatisch der Vorschau-Breite an, ohne dass sich das Layout verschiebt\n• Auto-Scroll zur Fundstelle: Die Vorschau springt direkt zur ersten markierten Textstelle auf der Seite\n• Schnell-Navigation & Zoom: ◀ / ▶ Buttons, Tastatursteuerung (↑ / ↓ / Enter), Zoom (− / Fit / +) sowie 'Alle auf-/zuklappen'\n• Asynchrones Background-Rendering mit Seiten-Cache für flüssiges Durchklicken",
    },
    {
        "version": "2.5.5",
        "date": "Aktuell",
        "title": "Präzisions-Autorenerkennung im Posteingang (DNB/Katalog-Priorität & Layout-Schutz)",
        "notes": "• Verbindliche Katalog-Autoren: Verifizierte Autoren aus DNB, OpenLibrary und Google Books überschreiben fehlerhafte OCR- und Layout-Fehlfunde verlässlich\n• Erweiterte Layout-Filterung: 'Autorinnen und Autoren', Herausgeber-Zeilen, Verlagsorte (z.B. ', Ulm', 'Heidelberg') und Rollenangaben werden zuverlässig von echten Buchautoren getrennt\n• Multi-Autoren-Erkennung: Erkennt Autorenteams auch bei Trennung durch Trennpunkte (·, •), Schrägstriche oder 'und'\n• Nahtloses Zusammenspiel mit DNB- und ISBN-Katalogen",
    },
    {
        "version": "2.5.4",
        "date": "Aktuell",
        "title": "Präfix- & Relevanzsuche im Katalog (Buchstaben- & Wortanfangspriorisierung)",
        "notes": "• Blitzschnelle Buchstabensuche: Schon die Eingabe einzelner Buchstaben (z.B. 'p') oder kurzer Fragmente findet sofort alle passenden Bücher\n• Relevanz-Ranking: Titel und Wörter, die mit dem Suchbegriff beginnen (z.B. 'Physik', 'Psychologie'), werden ganz oben priorisiert\n• Automatischer Buchstabenleisten-Reset: Die globale Suche setzt aktive A-Z-Filter automatisch zurück, sodass keine Suchtreffer verborgen bleiben\n• Mehrwort- & Teilwort-Matching über Titel, Autor, Fachbereich und Dateinamen",
    },
    {
        "version": "2.5.3",
        "date": "Aktuell",
        "title": "Fix: Buch-Öffnen & Reader-Start per Doppelklick",
        "notes": "• Behebt einen Scope-Fehler in der Reader-Initialisierung (QTimer), der verhinderte, dass sich Bücher per Doppelklick öffnen\n• Sichere Pfad-Auflösung und sofortige Ladebereitschaft für alle Bibliotheksbücher",
    },
    {
        "version": "2.5.2",
        "date": "Aktuell",
        "title": "Präzisions-Erkennung für Lehrbuch-Titel, Autoren & Web-Downloads",
        "notes": "• Robuste Titel- & Autoren-Hierarchie: Große Cover- und Titelseitenschriften schlagen Kleindruck-Titelei – kein versehentliches Überstimmen durch Verlags- oder Herstellungsmitarbeiter mehr\n• Web-Download Bereinigung: Filtert Portal-Präfixe (dokumen.pub, vdoc.pub etc.) sowie Dateinamen-Slugs sauber heraus und extrahiert eingebettete ISBNs\n• Flexible ISBN-10/13 Segmentierung: Erkennt ISBNs auch zuverlässig bei direkt anhängenden Auflagenangaben ('3-540-21882-3 29.Auflage')\n• Bereinigte DNB-Titel: Entfernt störende Katalog-Klauseln (Tabellenanzahl, Approbationsordnung) für saubere, repräsentative Buchtitel",
    },
    {
        "version": "2.5.1",
        "date": "Aktuell",
        "title": "Intelligente Posteingangs-Erkennung & OCR-tolerante Metadaten",
        "notes": "• Smarter Dateinamen-Parser: Automatische Zerlegung von akademischen Dateinamen in Autor, Buchtitel, Auflage und Erscheinungsjahr\n• Tiefer Impressum-Scan: Erweitert die Titelei-Suche auf bis zu 16 Seiten zur zuverlässigen Erkennung von Springer-, Hanser- und DNB-Impressumsdaten\n• OCR-tolerante ISBN-Erkennung: Erkennt ISBNs auch bei Scans mit typischen Scan-Fehlern (z. B. 'O' statt '0') und fehlenden Bindestrichen\n• Multi-Stufen-Fallback: Nie wieder leere Autoren- oder Titelangaben im Posteingang",
    },
    {
        "version": "2.5.0",
        "date": "Aktuell",
        "title": "All-in-One Search Capsule, FTS Buch-Akkordeon & Live-Seitenvorschau",
        "notes": "• All-in-One Search Capsule: Integriertes Spotlight-Kapseldesign mit sanfter Glow-Border und interaktivem Live-Trefferzähler\n• Buch-Akkordeon für Volltext-Treffer: Ergebnisse werden übersichtlich nach Büchern gruppiert und lassen sich auf- und zuklappen\n• Live-Seitenvorschau (Split-View): Direkte hochauflösende Dokumentenvorschau im rechten Inspector ohne Reader-Öffnung\n• Floating Reader-HUD: Sanft ausblendende Seitenanzeige beim Scrollen im fortlaufenden Lesemodus",
    },
    {
        "version": "2.4.1",
        "date": "Aktuell",
        "title": "Sofortige Startup-Update-Erkennung & Persistenter Nav-Badge",
        "notes": "• Thread-sichere Startup-Erkennung: Neue Versionen werden sofort beim Start signalisiert – unabhängig davon, in welchem Tab sich der Benutzer befindet\n• Persistenter Nav-Badge: Das Leucht-Badge am Scan & Sync Button bleibt auch beim Tab-Wechsel dauerhaft erhalten\n• 1-Klick-Toast-Aktivierung: Der Floating Toast erscheint unmittelbar nach Boot und führt direkt zum Update-Dialog",
    },
    {
        "version": "2.4.0",
        "date": "Aktuell",
        "title": "Fix: Exakter Seiten-Erhalt beim Scrollmodus-Wechsel",
        "notes": "• Perfekter Scroll-Übergang: Behebt den QtPdf-Eigenheitseffekt beim Umschalten von Einzelseite auf fortlaufendes Scrollen, sodass der Reader nie mehr an den Buchanfang springt\n• Unmittelbare Ziel-Ausrichtung: Sofortige Scrollbar- und Navigator-Justierung auf die genaue Leseposition",
    },
    {
        "version": "2.3.9",
        "date": "Aktuell",
        "title": "Optimierte Volltext-Navigation & Seiten-Erhalt im PDF-Reader",
        "notes": "• Intelligenter Seiten-Erhalt: Beim Umschalten zwischen Einzelseite und fortlaufender Ansicht bleibt die aktuelle Leseseite exakt erhalten\n• Nahtloser Suchmodus-Wechsel: Umschalten von Volltext auf Titel wechselt sofort und zuverlässig zurück zur Regal-/Tabellenansicht\n• Premium Such-Snippets: Eleganter Glashighlight-Look für Trefferwörter ohne störende Farbblöcke",
    },
    {
        "version": "2.3.8",
        "date": "Aktuell",
        "title": "Ultra-flüssige Volltextsuche & ruckelfreie Hintergrund-Indizierung",
        "notes": "• Ruckelfreie Hintergrund-Indizierung: Worker auf niedrigste Betriebssystem-Priorität gedrosselt mit 50-Seiten-Batching und CPU-Yields\n• Butterweiches Tippen: 220ms Smart-Debouncing verhindert UI-Lags bei schneller Tastatureingabe\n• Edles Kachel-Design: Original-Buchcover, harmonische Typografie und sauber ausgerichtete Aktions-Buttons\n• Absturzsicheres Öffnen: Modalloser Reader-Start mit automatischer Pfad-Heilung und Direktsprung zur Fundstelle",
    },
    {
        "version": "2.3.7",
        "date": "02.11.2026",
        "title": "High-Performance Volltext-Suche (SQLite FTS5) & Direktsprung",
        "notes": "• Blitzschnelle Volltext-Suche: Durchsucht alle archivierten Buchseiten in unter 10ms mit BM25-Relevanzranking\n• 1-Klick-Umschaltung im Katalog: Nahtlos zwischen Titelsuche und Volltext-Inhaltssuche wechseln\n• Direktsprung & Snippets: Text-Auszüge mit Suchbegriff-Hervorhebung und 1-Klick-Öffnen direkt auf der Fundstellen-Seite\n• Inkrementeller Hintergrund-Index: Asynchrones Einlesen im Scan & Sync Center mit Live-Fortschrittsanzeige",
    },
    {
        "version": "2.3.6",
        "date": "02.11.2026",
        "title": "Menschliche KI-Sprachausgabe (Neural Voice) für JARVIS Briefings",
        "notes": "• Ultra-realistische Sprachausgabe: Natürliche, menschliche KI-Stimme (Microsoft Florian Neural Voice) mit deutscher Satzmelodie und Betonung\n• Zuverlässiger Offline-Fallback: Automatische Umschaltung auf lokale Windows-Stimmen bei fehlender Internetverbindung\n• Fehlerbehebung TTS: Beseitigt Parsing- und Variablenfehler in der PowerShell-Sprachsynthese",
    },
    {
        "version": "2.3.5",
        "date": "01.11.2026",
        "title": "Cyber-Obsidian Design-Perfektionierung für Statistik & Analyse",
        "notes": "• Design-Upgrade Cockpit: Dezente Icon-Badges mit sanftem Glow und harmonische Typografie auf allen 4 KPI-Karten\n• Bereinigte Fakultäts-Kacheln: Saubere Farb-Indikatoren ohne störende Klammern oder Textversatz\n• Neues Histogramm für Publikationsjahre: Gradient-Füllbalken mit abgerundeten Ecken und Ø-Jahrgangsanzeige\n• Vektor-Icons & Lesbarkeit: Gestochen scharfe Vektor-Icons in den Bibliotheks-Highlights & Rekorden",
    },
    {
        "version": "2.3.4",
        "date": "01.11.2026",
        "title": "Neuer Statistik & Analyse Tab, Instant-Update-Erkennung & Pre-Warming",
        "notes": "• Neuer Statistik & Analyse Tab: Interaktives Cyber-Obsidian Dashboard mit Bestands-KPIs, Fakultäten-Verteilung, Publikations-Histogramm und Bibliotheks-Rekorden\n• Sofortige Update-Erkennung: Schnelle Hintergrund-Prüfung direkt beim App-Start mit leuchtendem Nav-Badge und 1-Klick-Update-Toast\n• Zero-Hitch Pre-Warming: Kein Ruckeln mehr beim ersten Öffnen von Katalog und Posteingang dank asynchronem Hintergrund-Cachen\n• Optimierte SQLite-Indizes: Blitzschnelle Duplikat- und Metadatenprüfungen in der Datenbank",
    },
    {
        "version": "2.3.3",
        "date": "01.11.2026",
        "title": "Smarte Skript-Erkennung im Posteingang & Performance-Boost für das Bücherregal",
        "notes": "• Smarte Skript-Erkennung: Erkennt Studienbriefe, Kurseinheiten und Vorlesungsskripte schon beim Hinzufügen\n• 1-Klick-Pill-Schalter in der Inbox: Nahtloses Wechseln zwischen 'Fachbuch' und 'Studienbrief / Skript'\n• Sofortiges Bücherregal-Rendering: Kein zögerliches Nach-unten-Wegkleckern der Kacheln mehr\n• Korrigierte 'Zuletzt hinzugefügt'-Sortierung: Sortiert primär nach echtem Aufnahmezeitpunkt in die Bibliothek\n• Bereinigung: Veraltete Legacy-Dateien und ungenutzte Module vollständig entfernt",
    },
    {
        "version": "2.3.2",
        "date": "01.11.2026",
        "title": "Cyber-Obsidian Design-Upgrade & Perfektionierte Tabellen-Typografie",
        "notes": "• Optimierte Spalten-Breiten & Padding: Keine abgeschnittenen Kategorien mehr (z. B. Wirtschaftswissenschaften)\n• Perfekt ausgerichtete Dropdown-Pfeile & zentrierte Status-Badges\n• Pixel-genau zentrierte Checkboxen in Kopfzeile und Datenzeilen\n• Ruhiges, klares Tabellenbild ohne Textversatz",
    },
    {
        "version": "2.3.1",
        "date": "01.11.2026",
        "title": "Posteingang Stabilitäts-Fix & Duplikatschutz beim Hinzufügen",
        "notes": "• Behoben: NameError 'threading' in refresh_inbox_view gefixt – kein Absturz mehr beim Wechsel in den Posteingang\n• Intelligenter Duplikatschutz: Verhindert Mehrfachkopien gleicher Dateien im Posteingang\n• Ghost-Queue Bereinigung: Nicht mehr existierende Dateien werden automatisch aufgeräumt",
    },
    {
        "version": "2.3.0",
        "date": "01.11.2026",
        "title": "Herausgeber-Erkennung beim Zusammenführen & Perfektioniertes Tabellen-Layout",
        "notes": "• Intelligente Autoren- und Herausgebererkennung ((Hrsg.) / Editoren / DNB) beim Verschmelzen von Buchkapiteln\n• Exakte vertikale und horizontale Ausrichtung aller Spalten in der Posteingangs-Tabelle (Checkboxen, Status-Pills, Aktionen)\n• Dynamische Spaltenbreiten verhindern Textabschneidungen oder ungewollte Versätze",
    },
    {
        "version": "2.2.9",
        "date": "01.11.2026",
        "title": "TOC-Deep-Scan, Smarte Kapitelsortierung & Stabilitäts-Upgrade",
        "notes": "• Automatischer Deep-Scan des Inhaltsverzeichnisses (TOC) zur Bestimmung der perfekten Buch-Reihenfolge\n• Analyse gedruckter Buch-Seitenzahlen auf den ersten Seiten aller Kapitel als treffsichere Sortierbasis\n• Deckblatt, Frontmatter, Inhaltsverzeichnis, Vorwort und Hauptteile ordnen sich vollautomatisch akkurat an\n• Zuverlässiges Öffnen des PDF-Merge-Studios mit gezielt ausgewählten Inbox-Dateien\n• Robuste SQLite-Sperrbehandlung (Busy Timeout & Graceful Schema Init)",
    },
    {
        "version": "2.2.8",
        "date": "01.11.2026",
        "title": "TOC-Deep-Scan & Automatische Inhaltsverzeichnis-Sortierung",
        "notes": "• Automatischer Deep-Scan des Inhaltsverzeichnisses (TOC) zur Bestimmung der perfekten Buch-Reihenfolge\n• Analyse gedruckter Buch-Seitenzahlen auf den ersten Seiten aller Kapitel als treffsichere Sortierbasis\n• Deckblatt, Frontmatter, Inhaltsverzeichnis, Vorwort und Hauptteile ordnen sich vollautomatisch akkurat an",
    },
    {
        "version": "2.2.7",
        "date": "01.11.2026",
        "title": "Gezieltes Zusammenführen & Intelligente Buch-Kapitelsortierung",
        "notes": "• PDF-Merge-Studio lädt bei Auswahl präzise nur die angehakten Kapitel/Dateien aus dem Posteingang statt des gesamten Ordners\n• Smarte Frontmatter-Erkennung: Deckblatt/BEGINN, Inhalt/TOC und Vorwort sortieren sich automatisch an den Anfang vor Teil I..VI\n• Dynamische Button-Beschriftung im Posteingang passend zur Anzahl ausgewählter Kapitel",
    },
    {
        "version": "2.2.6",
        "date": "01.11.2026",
        "title": "Turbo-Katalog & Zero-Freeze Großbuch-Architektur",
        "notes": "• Sofortiges, ruckelfreies Umschalten in den Katalog ohne Layout-Zucken der Kacheln\n• Zuverlässiges Öffnen riesiger Fachbücher (> 1200 Seiten / fast 1 GB) im SinglePage-Modus ohne Einfrieren oder Absturz",
    },
    {
        "version": "2.1.5",
        "date": "31.10.2026",
        "title": "Verfeinerte Multi-Kategorien-Zuordnung & Interdisziplinäre Fächer",
        "notes": "• Vollständige Multi-Kategorie-Erkennung für interdisziplinäre Bücher (DNB-Katalog, OpenLibrary & Inhaltsverzeichnis-Heuristik)\n• Editierbare Mehrfach-Auswahl in der Posteingangs-Tabelle mit automatischer Primärfach-Gewichtung\n• Saubere Übernahme aller zugewiesenen Fachbereiche in den Bibliothekskatalog",
    },
    {
        "version": "2.1.4",
        "date": "31.10.2026",
        "title": "Posteingang KI-Analyse Patch",
        "notes": "• Behoben: NameError bei der Duplikatsprüfung im Hintergrund-Analyse-Thread des Posteingangs gefixt\n• Schnelle automatische Extraktion von Metadaten, Autoren und Kategorien für neue PDFs in der Warteschlange",
    },
    {
        "version": "2.1.3",
        "date": "30.10.2026",
        "title": "Click-To-Edit Eingabefelder im Posteingang & Ruhiger Mauszeiger",
        "notes": "• Neue ClickToEditLineEdit-Komponente für Autor und Titel: Kein Schreibcursor oder Aktivierung beim reinen Maus-Hover\n• Cursor wechselt erst bei explizitem Linksklick in den Schreibmodus\n• Automatisches Zurücksetzen in den gesicherten Ruhemodus bei Fokusverlust",
    },
    {
        "version": "2.1.2",
        "date": "30.10.2026",
        "title": "Präzisions-Texthighlight im PDF-Reader, Instant-Inbox & Greifbare Lernzeit",
        "notes": "• Perfekt linientreues Texthighlight im PDF-Reader mit dynamischer Wortabstandsbrücke für Blocksatz, Inhaltsverzeichnisse & Glossare\n• Sofortiges Öffnen des Posteingangs ohne Verzögerung (Hintergrund-Dateisystemabgleich)\n• Klick-Fokus für Autoren- & Titelzeilen in der Warteschlange (kein versehentlicher Schreibmodus bei Maus-Hover)\n• Greifbare Lernzeit-Telemetrie mit exakter Seitenzahl und realistischen Lesezielen (50 S./Tag)",
    },
    {
        "version": "2.1.1",
        "date": "30.10.2026",
        "title": "Vollwertige Fach-Websuche, Live-Suchvorschläge & Inbox Stabilität",
        "notes": "• Entfesselte Fach-Websuche ohne künstliche Ausschlussfilter; Presets steuern intelligentes Relevanz-Scoring\n• Live-Autocomplete & Suchvorschläge in Echtzeit direkt bei der Eingabe\n• Behoben: Klickbarkeit und Initialisierung der Posteingangs-Ansicht wiederhergestellt",
    },
    {
        "version": "2.1.0",
        "date": "30.10.2026",
        "title": "Quick-Look Staging Preview, Shift-Multi-Select & Live Feedback",
        "notes": "• Sofortige Buch- und Reader-Vorschau per Doppelklick / Cover-Klick direkt in der Warteschlange\n• Flüssige Mehrfachauswahl via Shift-Klick für schnelle Stapelverarbeitung\n• Native interaktive Checkboxen & Non-blocking Toast-Benachrichtigung beim Einsortieren",
    },
    {
        "version": "2.0.9",
        "date": "30.10.2026",
        "title": "Multi-Faktor Duplikaterkennung, SQLite-Persistenz & Warteschlangen-UI",
        "notes": "• Intelligente Duplikaterkennung nach ISBN, Autor, Titel und Datei (keine Falschmeldungen bei gleichen Titeln verschiedener Autoren)\n• Dauerhafte Speicherung des Duplikat-Status in SQLite\n• Direkte Inline-Titelbearbeitung, ISBN-Badges & verfeinertes Cyber-Obsidian-Design",
    },
    {
        "version": "2.0.8",
        "date": "30.10.2026",
        "title": "Akademische Lernzeit-Telemetrie & Layout-Feinschliff",
        "notes": "• Neue Live-Metrik: Echtzeit-Berechnung des Studien- und Lesevolumens (~2 Min/Seite) über alle Fachbereiche\n• Intelligente Null-Seiten-Korrektur bei importierten Dokumenten\n• Optimierte Dashboard-Synchronisation",
    },
    {
        "version": "2.0.7",
        "date": "30.10.2026",
        "title": "OCR Dot-Leader Bereinigung & Scan-Inhaltsverzeichnis Patch",
        "notes": "• Eliminierung von OCR-Punktreihen-Artefakten (z.B. Cambridge IELTS)\n• Exakte Trennung von Unit-Nummern und Seitenzahlen bei Buch-Scans",
    },
    {
        "version": "2.0.6",
        "date": "30.10.2026",
        "title": "Inno Setup BMP Fix & Cache-Bereinigung",
        "notes": "• Behebt 'Bitmap image is not valid' durch saubere 24-Bit BMP Konvertierung\n• Bereinigung von veralteten Logs und ungenutzten Systemdateien",
    },
    {
        "version": "2.0.5",
        "date": "30.10.2026",
        "title": "Generischer TOC-Extractor & Codebase-Entschlackung",
        "notes": "• Vollständige Entfernung hardcodierter Buch-Tabellen (-276 Zeilen)\n• 100% dynamische Erkennung via Projektions-Histogramm und OCR-Filter",
    },
    {
        "version": "2.0.0",
        "date": "29.10.2026",
        "title": "Turbo CI Build-Pipeline & Instant TOC & Mega-PDF Performance",
        "notes": "• Bis zu 70% schnellere GitHub Actions Builds durch Elimination von 2.700 ungenutzten QML-Dateien\n• Behebt TOC-Parser regex import für alle Scan- und OCR-Inhaltsverzeichnisse\n• Fast-Start für gigantische PDFs (800+ MB öffnen jetzt in Millisekunden)",
    },
    {
        "version": "1.9.9",
        "date": "29.10.2026",
        "title": "TOC Parser Hotfix & Stream-Start Optimierung",
        "notes": "• Re-Import für Inhaltsverzeichnis-Parser nachgerüstet\n• Sofortige Ladebereitschaft bei großen Dokumenten",
    },
    {
        "version": "1.9.8",
        "date": "29.10.2026",
        "title": "High-Speed TOC, Crash-Schutz & Hintergrund-Update-Polling",
        "notes": "• Crash-Schutz: Sicheres Schließen des Readers auch während des Ladevorgangs\n• Bis zu 250x schnelleres Öffnen von Büchern ohne digitales Inhaltsverzeichnis (0.05s)\n• Automatisches Update-Polling alle 30 Minuten mit Live-Benachrichtigungsbanner\n• 2-Stufen Release Pipeline für blitzschnelle Patch-Bereitstellung",
    },
    {
        "version": "1.9.7",
        "date": "29.10.2026",
        "title": "Universal-Inhaltsverzeichnis: OCR-Erkennung für Buch-Scans & Layout-Engine",
        "notes": "• Automatischer Tesseract-OCR Fallback für rein bildbasierte Buchscans\n• Filter für Dummy-/Dateinamen-Bookmarks (z. B. '148.jpg', '0.pdf')\n• Erweiterte Layout-Engine für O'Reilly-, Suhrkamp- & Back-Matter-Verzeichnisse",
    },
    {
        "version": "1.9.6",
        "date": "29.10.2026",
        "title": "Scan & Sync Command-Dashboard & Live-Update-Zentrale",
        "notes": "• 4 Live-System-Metriken (Bücher, Seiten, Notizen, Windows-Tresor)\n• Integriertes Release- & Update-Center mit direkter 1-Klick-Installation und Versionshistorie\n• Farbige Echtzeit-Statuskonsole mit Schnellfilter-Optionen",
    },
    {
        "version": "1.9.5",
        "date": "29.10.2026",
        "title": "Windows DPAPI Tresor-Verschlüsselung & Geheimnisschutz",
        "notes": "• Sensible Zugangsdaten (Gmail App-Passwort, Kalender-URL, Tokens) hardwaregebunden via Windows DPAPI verschlüsselt\n• Write-Only Maskierung im JARVIS-Setup schützt vor Auslesen & Screenshots",
    },
    {
        "version": "1.9.4",
        "date": "28.10.2026",
        "title": "Asynchroner PDF-Stream-Loader & Metadaten-Heilung",
        "notes": "• Nicht-blockierender PDF-Reader mit Abbruch-Button und 25-Hz Progress-Throttling\n• Automatische ISBN-, Jahres- und Auflagen-Erkennung für Posteingangs-Bücher",
    },
    {
        "version": "1.9.3",
        "date": "28.10.2026",
        "title": "Cyber-Obsidian PDF-Ladebildschirm & Quick-Select",
        "notes": "• Dunkler Ladebildschirm mit Fortschrittsbalken für große Cloud-PDFs\n• Flüssige Mehrfachauswahl im Katalog & breitere Band-Badges",
    },
]


def check_for_updates() -> Tuple[bool, Optional[str], Optional[str], Optional[str]]:
    """Checks if a newer release is available on GitHub.
    Returns: (update_available, latest_version, download_url, release_notes)
    """
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Campus-Bibliothek-Updater",
        },
    )

    try:
        ssl_ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=8, context=ssl_ctx) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            tag_name = data.get("tag_name", "").lstrip("v").strip()
            if not tag_name:
                return False, None, None, None

            # Compare semantic versions
            if _is_version_greater(tag_name, CURRENT_VERSION):
                download_url = data.get("html_url", f"https://github.com/{GITHUB_REPO}/releases/latest")
                assets = data.get("assets", [])

                # 1. Bevorzuge schnelles Delta-Patch (<20 MB) statt vollständigem Installer (>300 MB)
                patch_url = None
                setup_url = None
                fallback_url = None

                for asset in assets:
                    name = asset.get("name", "").lower()
                    url_candidate = asset.get("browser_download_url")
                    if "patch" in name and name.endswith(".zip"):
                        patch_url = url_candidate
                    elif "setup" in name and name.endswith(".exe"):
                        setup_url = url_candidate
                    elif name.endswith(".exe") or name.endswith(".zip"):
                        fallback_url = url_candidate

                # Priorisiere Patch: lädt nur die geänderten Dateien (~18 MB) statt 330 MB
                download_url = patch_url or setup_url or fallback_url or download_url
                notes = data.get("body", "Keine Versionshinweise vorhanden.")
                return True, tag_name, download_url, notes
            return False, tag_name, None, None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # Repository or release not published yet
            return False, None, None, None
        friendly = humanize_error(e, "GitHub-Verbindung fehlgeschlagen")
        return False, None, None, friendly
    except Exception as e:
        friendly = humanize_error(e, "Update-Prüfung fehlgeschlagen")
        return False, None, None, friendly


def fetch_recent_releases(limit: int = 4) -> List[Dict[str, str]]:
    """Fetches recent GitHub releases for the What's New / Update feed, falling back to local changelog."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page={limit}"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Campus-Bibliothek-Updater",
        },
    )
    try:
        ssl_ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=6, context=ssl_ctx) as resp:
            items = json.loads(resp.read().decode("utf-8"))
            if isinstance(items, list) and items:
                out: List[Dict[str, str]] = []
                seen_versions = set()
                for fb in FALLBACK_CHANGELOG:
                    top_tag = str(items[0].get("tag_name", "")).lstrip("v").strip()
                    if _is_version_greater(fb["version"], top_tag):
                        out.append(fb)
                        seen_versions.add(fb["version"])

                for rel in items[:limit]:
                    tag = str(rel.get("tag_name", "")).lstrip("v").strip()
                    if tag in seen_versions:
                        continue
                    seen_versions.add(tag)
                    name = str(rel.get("name") or f"Version {tag}").strip()
                    pub = str(rel.get("published_at") or "")[:10]
                    body = str(rel.get("body") or "").strip()
                    if not body:
                        body = "Stabilitäts- und Performance-Verbesserungen."
                    out.append({
                        "version": tag,
                        "date": pub or "Release",
                        "title": name,
                        "notes": body[:280] + ("..." if len(body) > 280 else ""),
                    })
                return out[:limit]
    except Exception:
        pass
    return FALLBACK_CHANGELOG[:limit]


def _is_version_greater(remote: str, current: str) -> bool:
    """Compares two semver version strings."""
    try:
        def parse_parts(v: str):
            return [int(x) for x in v.split(".") if x.isdigit()]
        r_parts = parse_parts(remote)
        c_parts = parse_parts(current)
        return r_parts > c_parts
    except Exception:
        return remote != current
