# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Point d'entrée de l'exécutable Emerit (PyInstaller) : fenêtre Qt avec collecte, tâches et guide temps réel."""

import sys

from emerit.app.qt import main

if __name__ == "__main__":
    sys.exit(main())
