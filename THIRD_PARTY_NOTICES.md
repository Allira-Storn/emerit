# Third-party notices

Emerit is free software released under the GNU General Public License, version 3 or later, with additional terms
under its section 7 on the names Emerit and Allira (see `LICENSE`, shipped with the application). The complete source
for each published version is available from <https://github.com/Allira-Storn/emerit>. Select the
`vX.Y.Z` tag matching the installed version.

The distributed application bundles the following components. Their licence texts are shipped with the executable in
the `_internal\licenses\` folder (portable folder and installation folder alike) and in `licenses/` of the source
archive.

| Component | Version | Licence | Notes |
|-----------|---------|---------|-------|
| Mineral availability table | Wiki revision 167592 | CC BY-SA 3.0 Unported | Adapted from [*Miner* by Elite Dangerous Wiki contributors](https://elite-dangerous.fandom.com/wiki/Miner?oldid=167592). The wiki’s table is restructured into ring and method groups in `asteroid_mining.toml`. See [page history](https://elite-dangerous.fandom.com/wiki/Miner?action=history) and [licence](https://creativecommons.org/licenses/by-sa/3.0/legalcode). |
| Python | 3.13 | PSF License | Interpreter embedded by PyInstaller. Licence text: `licenses/PSF-Python-3.13.txt`, which also states the conditions of the Windows build (Microsoft Distributable Code: the Visual C++ runtime, `VCRUNTIME140*.dll`). |
| OpenSSL | 3 | Apache License 2.0 | `libcrypto-3.dll` and `libssl-3.dll`, shipped with the Python interpreter for HTTPS. Licence text: `licenses/Apache-2.0-OpenSSL.txt`. |
| libffi | 3 | MIT | `libffi-8.dll`, shipped with the Python interpreter (`ctypes`). Licence text: `licenses/MIT-libffi.txt`. |
| Qt 6 (via PySide6, PySide6-Essentials, PySide6-Addons, shiboken6) | 6.11 | GNU LGPL v3 | Used through dynamic linking only: the Qt libraries are shipped as separate DLL files that can be replaced by the user, as the LGPL requires. Licence text: `licenses/LGPL-3.0.txt`. Qt is a trademark of The Qt Company Ltd. |
| pyzmq | 27 | BSD 3-Clause | Python bindings for ZeroMQ, used to receive the EDDN feed. Licence text: `licenses/BSD-3-Clause-pyzmq.txt`; its event-loop helpers derive from Tornado (Apache License 2.0, `licenses/Apache-2.0-tornado.txt`). |
| libzmq (statically linked in the pyzmq wheel) | 4.3 | MPL 2.0 | ZeroMQ messaging library, unmodified. Licence text: `licenses/MPL-2.0-libzmq.txt`; source code: <https://github.com/zeromq/libzmq>. |
| libsodium (statically linked in the pyzmq wheel) | 1 | ISC | Cryptographic library required by libzmq; Emerit does not use encrypted sockets. Licence text: `licenses/ISC-libsodium.txt`. |
| PyInstaller | 6 | GNU GPL v2 or later, with the bootloader exception | Build tool. Only its bootloader is embedded in the executable; the exception allows this without affecting Emerit's own licence. |
| Inno Setup | 6 | Inno Setup License | Installer builder; the installer stub is embedded in `Emerit-<version>-setup.exe`. |
| Tabler Icons (one glyph) | – | MIT | The pin of the pinned sheets (`app/pins_qt.py`) is drawn after Tabler's "pin" icon. Licence text: `licenses/MIT-tabler-icons.txt`. |

When Python, PySide6 or pyzmq are upgraded, the matching file in `licenses/` is refreshed from the new package.

Emerit also relies on publicly available game data and community data described in `DATA_SOURCES.md`.

Elite Dangerous is a trademark of Frontier Developments plc. Emerit is an independent tool and is not affiliated
with, endorsed by or supported by Frontier Developments.

## EDDI rare commodity identities

The rare commodity identity catalogue is derived from EDCD/EDDI, licensed under Apache-2.0.
Only identifiers explicitly marked rare were retained; prices and other code are not included.
Source: https://github.com/EDCD/EDDI/blob/develop/DataDefinitions/CommodityDefinition.cs
(retrieved 2026-11-06). The licence is reproduced in licenses/EDDI-LICENSE.md.
