"""Machine identity: laptop vs desktop, board, CPU, battery.

WinFan adapts to the chassis it runs on:
- desktops usually expose controllable fans through the SuperIO chip;
- laptops usually manage fans in the embedded controller (EC) and the
  right expectation is monitoring-only.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from functools import lru_cache

import psutil

# SMBIOS chassis types (Win32_SystemEnclosure.ChassisTypes)
_LAPTOP = {8, 9, 10, 11, 12, 14, 18, 21, 30, 31, 32}
_DESKTOP = {3, 4, 5, 6, 7, 13, 15, 16, 17, 24, 35, 36}


@dataclass(frozen=True)
class MachineInfo:
    chassis: str          # "laptop" | "desktop" | "unknown"
    manufacturer: str
    model: str
    board: str
    cpu_name: str
    has_battery: bool

    @property
    def chassis_label(self) -> str:
        return {"laptop": "Laptop", "desktop": "Desktop"}.get(self.chassis, "PC")


def _wmi_query() -> dict:
    """One PowerShell round-trip for chassis + board identity."""
    script = (
        "$e=Get-CimInstance Win32_SystemEnclosure;"
        "$c=Get-CimInstance Win32_ComputerSystem;"
        "$b=Get-CimInstance Win32_BaseBoard;"
        "Write-Output ('CHASSIS=' + ($e.ChassisTypes -join ','));"
        "Write-Output ('PCTYPE=' + $c.PCSystemType);"
        "Write-Output ('MAKER=' + $c.Manufacturer);"
        "Write-Output ('MODEL=' + $c.Model);"
        "Write-Output ('BOARD=' + $b.Manufacturer + ' ' + $b.Product)")
    out = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    fields = {}
    for line in out.stdout.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            fields[k.strip()] = v.strip()
    if "CHASSIS" not in fields:
        raise RuntimeError("WMI query returned incomplete data")
    pctype = fields.get("PCTYPE", "")
    return {
        "chassis_types": {int(x) for x in fields["CHASSIS"].split(",")
                          if x.strip().isdigit()},
        "pc_system_type": int(pctype) if pctype.isdigit() else 0,
        "manufacturer": fields.get("MAKER", ""),
        "model": fields.get("MODEL", ""),
        "board": fields.get("BOARD", "").strip(),
    }


def _cpu_name() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
    except Exception:
        import platform
        return platform.processor() or "Unknown"


@lru_cache(maxsize=1)
def detect() -> MachineInfo:
    battery = None
    try:
        battery = psutil.sensors_battery()
    except Exception:
        pass
    has_battery = battery is not None

    manufacturer = model = board = ""
    chassis = "unknown"
    try:
        wmi = _wmi_query()
        manufacturer, model, board = wmi["manufacturer"], wmi["model"], wmi["board"]
        types = wmi["chassis_types"]
        if types & _LAPTOP or wmi["pc_system_type"] == 2:
            chassis = "laptop"
        elif types & _DESKTOP:
            chassis = "desktop"
    except Exception:
        pass
    if chassis == "unknown":
        chassis = "laptop" if has_battery else "desktop"

    return MachineInfo(
        chassis=chassis,
        manufacturer=manufacturer,
        model=model,
        board=board,
        cpu_name=_cpu_name(),
        has_battery=has_battery,
    )
