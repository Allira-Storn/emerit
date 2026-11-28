# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Application Emerit : noyau applicatif (collecte, tâches automatiques, suivi temps réel) et interface Qt.

Le noyau (`engine`, `jobs`, `live`, `views`) ne dépend pas de Qt et se teste sans interface ; `qt` n'est
importé que par la commande `emerit ui` et par l'exécutable empaqueté.
"""
