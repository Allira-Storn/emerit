# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Journalisation locale : console et fichier tournant. Aucun contenu de journal du jeu n'est journalisé."""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def configure_logging(level: str, log_dir: Path | None) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    stream = sys.stderr
    if stream is not None:
        # Un exécutable sans console n'a pas de sortie d'erreur : seul le fichier reçoit alors la journalisation.
        try:
            if not stream.isatty() and hasattr(stream, "reconfigure"):
                # Sortie redirigée vers un fichier ou un tube : UTF-8 plutôt que la page de code locale.
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
        console = logging.StreamHandler(stream)
        console.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(console)
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_dir / "emerit.log", maxBytes=10_000_000, backupCount=5, encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(file_handler)
