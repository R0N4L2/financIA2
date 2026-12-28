"""Tarea programada de Windows (solo el usuario actual, sin administrador) para la ejecución automática.

Se registra con un XML porque ``schtasks /Create`` por parámetros no permite funcionar con batería ni
recuperar una ejecución perdida, y el equipo de referencia es un portátil. La tarea despierta cada
hora; ``auto.due`` decide si toca trabajar.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

TASK_NAME = "FinancIA2 automatico"
_TEMPLATE = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>FinancIA2: senales y carteras (solo modo paper).</Description></RegistrationInfo>
  <Triggers><TimeTrigger>
    <Repetition><Interval>PT1H</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    <StartBoundary>{start}</StartBoundary><Enabled>true</Enabled>
  </TimeTrigger></Triggers>
  <Principals><Principal id="Author">
    <LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>
  </Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author"><Exec>
    <Command>{command}</Command><Arguments>-m financia2.desktop --tarea</Arguments>
    <WorkingDirectory>{folder}</WorkingDirectory>
  </Exec></Actions>
</Task>
"""


def supported() -> bool:
    return sys.platform == "win32"


def task_xml(python: Path, folder: Path, start: datetime) -> str:
    # pythonw.exe no abre una consola negra cada hora.
    windowed = python.with_name("pythonw.exe")
    return _TEMPLATE.format(start=start.strftime("%Y-%m-%dT%H:%M:%S"), folder=escape(str(folder)),
                            command=escape(str(windowed if windowed.exists() else python)))


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, errors="replace", timeout=30,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def installed() -> bool:
    return supported() and _schtasks("/Query", "/TN", TASK_NAME).returncode == 0


def install(folder: Path) -> None:
    if not supported():
        raise ValueError("La tarea programada solo está disponible en Windows")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "tarea.xml"
        path.write_text(task_xml(Path(sys.executable), folder, datetime.now()), encoding="utf-16")
        done = _schtasks("/Create", "/TN", TASK_NAME, "/XML", str(path), "/F")
    if done.returncode != 0:
        raise ValueError(f"Windows no permitió crear la tarea: {(done.stderr or done.stdout).strip()[:200]}")


def remove() -> None:
    if installed():
        done = _schtasks("/Delete", "/TN", TASK_NAME, "/F")
        if done.returncode != 0:
            raise ValueError(f"Windows no permitió quitar la tarea: {(done.stderr or done.stdout).strip()[:200]}")
