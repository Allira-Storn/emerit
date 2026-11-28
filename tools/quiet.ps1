# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
<#
No Windows error dialog for this shell nor for anything it starts.

Dot-source it before launching a process outside pytest on a machine where someone is using the desktop: a Python
diagnostic, the packaged executable, a build.

    . tools\quiet.ps1; .venv\Scripts\python -X utf8 some_diagnostic.py

Windows shows a modal box when a process cannot start ("application error") or crashes, unless its error mode says
otherwise, and a process inherits the error mode of the one that starts it. The test suite sets it for its own
processes (tests/conftest.py, tools/run_tests.py). Dot-source this file for a shell that launches a diagnostic.
#>
if (-not ('Emerit.ErrorMode' -as [type])) {
    Add-Type -Namespace Emerit -Name ErrorMode -MemberDefinition @'
[DllImport("kernel32.dll")] public static extern uint GetErrorMode();
[DllImport("kernel32.dll")] public static extern uint SetErrorMode(uint mode);
'@
}
# SEM_FAILCRITICALERRORS (0x0001), SEM_NOGPFAULTERRORBOX (0x0002), SEM_NOOPENFILEERRORBOX (0x8000)
[void][Emerit.ErrorMode]::SetErrorMode([Emerit.ErrorMode]::GetErrorMode() -bor 0x8003)
