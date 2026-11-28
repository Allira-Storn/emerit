# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Petits secrets de l'application, chiffrés pour ta session Windows (DPAPI).

Une adresse de webhook Discord porte un jeton qui permet d'écrire dans un salon : saisie dans l'onglet Réglages,
elle vit en base chiffrée par `CryptProtectData`, que seule ta session
Windows sait déchiffrer. Une copie de la base, une sauvegarde ou un diagnostic ne la montrent donc jamais en clair.
Hors de Windows, faute de DPAPI, elle n'est qu'encodée, et son préfixe le dit.
"""

from __future__ import annotations

import base64
import ctypes
import sys

DPAPI_PREFIX = "dpapi:"
ENCODED_PREFIX = "b64:"
_UI_FORBIDDEN = 0x1  # CRYPTPROTECT_UI_FORBIDDEN : jamais de fenêtre de saisie


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    """Chiffre (`protect`) ou déchiffre un bloc pour l'utilisateur Windows courant."""
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    blob_pointer = ctypes.POINTER(_Blob)
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    function.argtypes = [
        blob_pointer,
        ctypes.c_void_p,
        blob_pointer,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        blob_pointer,
    ]
    function.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = _Blob()
    if not function(ctypes.byref(source), None, None, None, None, _UI_FORBIDDEN, ctypes.byref(result)):
        raise OSError(ctypes.get_last_error(), "DPAPI : chiffrement impossible" if protect else "DPAPI : illisible")
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(result.pbData, ctypes.c_void_p))


def protect(text: str) -> str:
    """Forme stockable d'un secret : chiffrée par DPAPI sous Windows, seulement encodée ailleurs."""
    data = text.encode("utf-8")
    if sys.platform == "win32":
        return DPAPI_PREFIX + base64.b64encode(_dpapi(data, protect=True)).decode("ascii")
    return ENCODED_PREFIX + base64.b64encode(data).decode("ascii")


def unprotect(stored: str) -> str:
    """Le secret en clair ; ValueError si la forme stockée n'est pas lisible ici (autre session, autre machine)."""
    if stored.startswith(DPAPI_PREFIX):
        if sys.platform != "win32":
            raise ValueError("secret chiffré par une session Windows : illisible ici")
        try:
            return _dpapi(base64.b64decode(stored[len(DPAPI_PREFIX) :]), protect=False).decode("utf-8")
        except OSError as exc:
            raise ValueError("secret chiffré par une autre session Windows : à saisir de nouveau") from exc
    if stored.startswith(ENCODED_PREFIX):
        return base64.b64decode(stored[len(ENCODED_PREFIX) :]).decode("utf-8")
    raise ValueError("secret stocké sous une forme inconnue")
