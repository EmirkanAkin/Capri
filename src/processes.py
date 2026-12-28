"""
Capri — Yardımcı programları çalıştırma
=======================================
Oyunun kendi motoru, repak / retoc, PowerShell ve nvidia-smi pencere açmadan, süre sınırıyla ve UTF-8 çıktıyla buradan
çalışır. Windows araçları PATH'ten ya da çalışma klasöründen değil, doğrudan sistem klasöründen açılır: oyun klasörüne
konmuş aynı adlı bir program çalıştırılamaz.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
from pathlib import Path
from subprocess import SubprocessError, TimeoutExpired
from typing import Any, Sequence, Union

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run(args: Sequence[Union[str, Path]], *, timeout: float, **options: Any) -> "subprocess.CompletedProcess[str]":
    return subprocess.run([str(arg) for arg in args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=NO_WINDOW, timeout=timeout, **options)


def system_tool(name: str) -> Path:
    """System32 altındaki program (ör. "nvidia-smi.exe")."""
    folder = ""
    if os.name == "nt":
        buffer = ctypes.create_unicode_buffer(260)
        folder = buffer.value if ctypes.windll.kernel32.GetSystemDirectoryW(buffer, 260) else ""
    return Path(folder or r"C:\Windows\System32") / name


def powershell(script: str, *, timeout: float, **options: Any) -> "subprocess.CompletedProcess[str]":
    exe = system_tool("WindowsPowerShell/v1.0/powershell.exe")
    return run([exe, "-NoProfile", "-NonInteractive", "-Command", script], timeout=timeout, **options)


__all__ = ["run", "powershell", "system_tool", "NO_WINDOW", "SubprocessError", "TimeoutExpired"]
