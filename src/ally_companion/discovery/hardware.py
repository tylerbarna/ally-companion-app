"""Dynamic Windows handheld hardware profile detection."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

from ..safety import strip_powershell_clixml
from ..transport.base import HandheldTransport
from .handheld_profiles import classify_handheld_profile

_FAMILY_ID_TO_DEVICE_CLASS: dict[str, str] = {
    "rog_ally_rc71l": "rog_ally_z1",
    "rog_ally_x_rc72la": "rog_ally_x",
    "rog_xbox_ally_rc73ya": "rog_xbox_ally",
    "rog_xbox_ally_x_rc73xa": "rog_xbox_ally_x",
    "lenovo_legion_go": "legion_go",
    "msi_claw": "msi_claw",
    "steam_deck_windows": "steam_deck_windows",
    "generic_windows_handheld": "windows_handheld",
}


@dataclass(frozen=True)
class HardwareProfile:
    manufacturer: str
    model: str
    system_family: str
    device_class: str
    friendly_name: str
    total_ram_gb: float
    os_caption: str
    os_build: str
    advisories: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def classify_handheld_model(
    manufacturer: str,
    model: str,
    system_family: str = "",
    *,
    baseboard_product: str = "",
    bios_version: str = "",
    gpu_name: str = "",
    total_ram_bytes: int = 0,
) -> tuple[str, str, list[str]]:
    """Classify handheld model dynamically across all 8 handheld device families."""
    prof = classify_handheld_profile(
        manufacturer=manufacturer,
        model=model,
        baseboard_product=baseboard_product,
        bios_version=bios_version,
        gpu_name=gpu_name,
        total_ram_bytes=total_ram_bytes,
        system_family=system_family,
    )
    blob = f"{manufacturer} {model} {system_family}".lower()
    if prof.family_id == "generic_windows_handheld" and "asus" in blob and "ally" in blob:
        return "rog_ally_other", f"{model or 'ASUS ROG Ally'}", list(prof.advisories)
    if prof.family_id == "rog_ally_rc71l":
        return "rog_ally_z1", "ASUS ROG Ally (2023 RC71L)", list(prof.advisories)
    device_class = _FAMILY_ID_TO_DEVICE_CLASS.get(prof.family_id, "windows_handheld")
    friendly = prof.display_name
    if prof.family_id == "generic_windows_handheld" and not (manufacturer.strip() or model.strip()):
        friendly = "Windows Gaming PC"
    return device_class, friendly, list(prof.advisories)


def parse_wmi_hardware_json(payload: str) -> HardwareProfile:
    cleaned = strip_powershell_clixml(payload or "").strip()
    raw = json.loads(cleaned)
    mfg = str(raw.get("manufacturer") or raw.get("Manufacturer") or "").strip()
    model = str(raw.get("model") or raw.get("Model") or "").strip()
    family = str(raw.get("system_family") or raw.get("SystemFamily") or "").strip()
    board = str(raw.get("baseboard_product") or raw.get("Product") or "").strip()
    bios = str(raw.get("bios_version") or raw.get("SMBIOSBIOSVersion") or "").strip()
    gpu = str(raw.get("gpu_name") or raw.get("GpuName") or "").strip()
    ram_gb = round(float(raw.get("total_ram_gb") or 0.0), 1)
    ram_bytes = int(raw.get("total_ram_bytes") or int(ram_gb * (1024**3)))
    if ram_gb <= 0.0 and ram_bytes > 0:
        ram_gb = round(ram_bytes / float(1024**3), 1)
    device_class, friendly, advisories = classify_handheld_model(
        mfg,
        model,
        family,
        baseboard_product=board,
        bios_version=bios,
        gpu_name=gpu,
        total_ram_bytes=ram_bytes,
    )
    return HardwareProfile(
        manufacturer=mfg,
        model=model,
        system_family=family,
        device_class=device_class,
        friendly_name=friendly,
        total_ram_gb=ram_gb,
        os_caption=str(raw.get("os_caption") or raw.get("Caption") or "").strip(),
        os_build=str(raw.get("os_build") or raw.get("BuildNumber") or "").strip(),
        advisories=advisories,
    )


def detect_hardware_profile(transport: HandheldTransport) -> HardwareProfile:
    ps = r"""
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'SilentlyContinue'
$cs = Get-CimInstance Win32_ComputerSystem | Select-Object -First 1
$os = Get-CimInstance Win32_OperatingSystem | Select-Object -First 1
$bb = Get-CimInstance Win32_BaseBoard | Select-Object -First 1
$bios = Get-CimInstance Win32_BIOS | Select-Object -First 1
$gpu = Get-CimInstance Win32_VideoController | Select-Object -First 1
$ramBytes = if ($cs -and $cs.TotalPhysicalMemory) { [int64]$cs.TotalPhysicalMemory } else { 0 }
$ram = [math]::Round(($ramBytes / 1GB), 1)
@{
  manufacturer = if ($cs) { [string]$cs.Manufacturer } else { '' }
  model = if ($cs) { [string]$cs.Model } else { '' }
  system_family = if ($cs) { [string]$cs.SystemFamily } else { '' }
  baseboard_product = if ($bb) { [string]$bb.Product } else { '' }
  bios_version = if ($bios) { [string]$bios.SMBIOSBIOSVersion } else { '' }
  gpu_name = if ($gpu) { [string]$gpu.Name } else { '' }
  total_ram_bytes = $ramBytes
  total_ram_gb = $ram
  os_caption = if ($os) { [string]$os.Caption } else { '' }
  os_build = if ($os) { [string]$os.BuildNumber } else { '' }
} | ConvertTo-Json -Compress
"""
    res = transport.run_powershell(ps, timeout=20)
    if not res.ok or not res.stdout.strip():
        return HardwareProfile(
            manufacturer="",
            model="",
            system_family="",
            device_class="unknown",
            friendly_name="Windows Handheld",
            total_ram_gb=0.0,
            os_caption="",
            os_build="",
            advisories=[],
        )
    return parse_wmi_hardware_json(res.stdout)
