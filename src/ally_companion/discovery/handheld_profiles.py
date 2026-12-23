"""Multi-handheld Windows hardware family classification and capability profiles."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any

from ..safety import strip_powershell_clixml
from ..transport.base import HandheldTransport

ALL_HANDHELD_FAMILY_IDS: tuple[str, ...] = (
    "rog_ally_rc71l",
    "rog_ally_x_rc72la",
    "rog_xbox_ally_rc73ya",
    "rog_xbox_ally_x_rc73xa",
    "lenovo_legion_go",
    "msi_claw",
    "steam_deck_windows",
    "generic_windows_handheld",
)

_ASUS_ACSE_PROFILE_GLOBS: tuple[str, ...] = (
    r"%LOCALAPPDATA%\Packages\B9ECED6F.ArmouryCrateSE_*\LocalState\ConsoleGameProfile\*",
    r"%LOCALAPPDATA%\Packages\B9ECED6F.ArmouryCrateSE_*\LocalState\GamePadCustomize\*",
    r"%USERPROFILE%\Documents\ArmouryCrateProfiles\*",
)

_LENOVO_LEGION_SPACE_PROFILE_GLOBS: tuple[str, ...] = (
    r"%LOCALAPPDATA%\Lenovo\LegionSpace\*",
    r"%PROGRAMDATA%\Lenovo\LegionSpace\*",
    r"%APPDATA%\LegionSpace\Profiles\*",
    r"%USERPROFILE%\Documents\LegionSpace\Profiles\*",
)

_MSI_CENTER_M_PROFILE_GLOBS: tuple[str, ...] = (
    r"%PROGRAMDATA%\MSI\MSI Center M\*",
    r"%LOCALAPPDATA%\MSI\MSI Center M\*",
    r"%USERPROFILE%\Documents\MSI Center M\Profiles\*",
)

_RC71L_MICROSD_THERMAL_ADVISORY = (
    "ASUS ROG Ally (2023 RC71L) detected: this revision routes exhaust warmth close to the microSD slot. "
    "Large AAA installs stay cooler and load faster on the internal NVMe SSD."
)

# Nominal battery capacities in Wh from official OEM hardware specifications.
BATTERY_WH_ROG_ALLY_RC71L = 40.0
BATTERY_WH_ROG_ALLY_X_RC72LA = 80.0
BATTERY_WH_ROG_XBOX_ALLY_RC73YA = 60.0
BATTERY_WH_ROG_XBOX_ALLY_X_RC73XA = 80.0
BATTERY_WH_LEGION_GO_83E1 = 49.2
BATTERY_WH_LEGION_GO_S = 55.5
BATTERY_WH_MSI_CLAW_A1M = 53.0
BATTERY_WH_MSI_CLAW_7_AI_PLUS = 54.5
BATTERY_WH_MSI_CLAW_8_AI_PLUS = 80.0
BATTERY_WH_STEAM_DECK_JUPITER = 40.0
BATTERY_WH_STEAM_DECK_GALILEO = 50.0

_GENERIC_PLACEHOLDER_MODELS = frozenset({
    "",
    "system product name",
    "to be filled by o.e.m.",
    "default string",
    "standard pc",
})


@dataclass(frozen=True)
class HandheldProfile:
    """Capability, OEM control suite, and thermal profile for a Windows gaming handheld or PC."""

    family_id: str
    display_name: str
    vendor: str
    oem_control_app: str
    oem_profile_globs: tuple[str, ...]
    has_microsd_thermal_advisory: bool
    supports_xbox_fse_native: bool
    nominal_battery_wh: float | None
    notes: str

    @property
    def advisories(self) -> list[str]:
        if self.has_microsd_thermal_advisory:
            return [_RC71L_MICROSD_THERMAL_ADVISORY]
        return []

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["oem_profile_globs"] = list(self.oem_profile_globs)
        payload["advisories"] = self.advisories
        return payload


def _contains_token(blob: str, token: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(token.lower())}(?![a-z0-9])", blob))


def classify_handheld_profile(
    manufacturer: str = "",
    model: str = "",
    baseboard_product: str = "",
    bios_version: str = "",
    gpu_name: str = "",
    total_ram_bytes: int = 0,
    *,
    system_family: str = "",
) -> HandheldProfile:
    """Classify a Windows handheld or PC from SMBIOS, baseboard, BIOS, GPU, and RAM metadata."""
    mfg = (manufacturer or "").strip()
    mdl = (model or "").strip()
    board = (baseboard_product or "").strip()
    bios = (bios_version or "").strip()
    gpu = (gpu_name or "").strip()
    fam = (system_family or "").strip()
    ram_bytes = max(0, int(total_ram_bytes or 0))
    ram_gib = ram_bytes / float(1024**3) if ram_bytes > 0 else 0.0

    id_blob = f"{mfg} {mdl} {board} {bios} {fam}".lower()
    gpu_low = gpu.lower()
    mfg_low = mfg.lower()

    # 1. ASUS ROG Ally X (RC72LA)
    if "rc72la" in id_blob:
        return HandheldProfile(
            family_id="rog_ally_x_rc72la",
            display_name="ASUS ROG Ally X (RC72LA)",
            vendor="ASUS",
            oem_control_app="Armoury Crate SE",
            oem_profile_globs=_ASUS_ACSE_PROFILE_GLOBS,
            has_microsd_thermal_advisory=False,
            supports_xbox_fse_native=False,
            nominal_battery_wh=BATTERY_WH_ROG_ALLY_X_RC72LA,
            notes="80 Wh battery revision with relocated UHS-II microSD reader and Armoury Crate SE user profiles.",
        )

    # 2. ASUS ROG Ally (2023 RC71L)
    if "rc71l" in id_blob:
        return HandheldProfile(
            family_id="rog_ally_rc71l",
            display_name="ASUS ROG Ally (RC71L)",
            vendor="ASUS",
            oem_control_app="Armoury Crate SE",
            oem_profile_globs=_ASUS_ACSE_PROFILE_GLOBS,
            has_microsd_thermal_advisory=True,
            supports_xbox_fse_native=False,
            nominal_battery_wh=BATTERY_WH_ROG_ALLY_RC71L,
            notes="40 Wh battery revision; surfaces microSD thermal placement advisory for large exFAT game moves.",
        )

    # 3. ASUS ROG Xbox Ally X (RC73XA) - checked before RC73YA / 'xbox ally' prefix
    if "rc73xa" in id_blob or "xbox ally x" in id_blob:
        return HandheldProfile(
            family_id="rog_xbox_ally_x_rc73xa",
            display_name="ASUS ROG Xbox Ally X (RC73XA)",
            vendor="ASUS",
            oem_control_app="Armoury Crate SE",
            oem_profile_globs=_ASUS_ACSE_PROFILE_GLOBS,
            has_microsd_thermal_advisory=False,
            supports_xbox_fse_native=True,
            nominal_battery_wh=BATTERY_WH_ROG_XBOX_ALLY_X_RC73XA,
            notes="80 Wh native Windows 11 Xbox Full Screen Experience handheld with Armoury Crate SE integration.",
        )

    # 4. ASUS ROG Xbox Ally (RC73YA)
    if "rc73ya" in id_blob or "xbox ally" in id_blob or _contains_token(id_blob, "rc73"):
        if ram_gib >= 22.0 and "rc73ya" not in id_blob and "xbox ally" not in mdl.lower():
            return HandheldProfile(
                family_id="rog_xbox_ally_x_rc73xa",
                display_name="ASUS ROG Xbox Ally X (RC73XA)",
                vendor="ASUS",
                oem_control_app="Armoury Crate SE",
                oem_profile_globs=_ASUS_ACSE_PROFILE_GLOBS,
                has_microsd_thermal_advisory=False,
                supports_xbox_fse_native=True,
                nominal_battery_wh=BATTERY_WH_ROG_XBOX_ALLY_X_RC73XA,
                notes="80 Wh native Windows 11 Xbox Full Screen Experience handheld with Armoury Crate SE integration.",
            )
        return HandheldProfile(
            family_id="rog_xbox_ally_rc73ya",
            display_name="ASUS ROG Xbox Ally (RC73YA)",
            vendor="ASUS",
            oem_control_app="Armoury Crate SE",
            oem_profile_globs=_ASUS_ACSE_PROFILE_GLOBS,
            has_microsd_thermal_advisory=False,
            supports_xbox_fse_native=True,
            nominal_battery_wh=BATTERY_WH_ROG_XBOX_ALLY_RC73YA,
            notes="60 Wh native Windows 11 Xbox Full Screen Experience handheld with Armoury Crate SE integration.",
        )

    # 5. Lenovo Legion Go / Go S
    is_lenovo = "lenovo" in id_blob
    has_legion_go_sku = any(tok in id_blob for tok in ("83e1", "83n0", "83l3", "8apu1"))
    if "legion go" in id_blob or (is_lenovo and has_legion_go_sku) or any(
        mdl.lower().startswith(pref) or board.lower().startswith(pref) for pref in ("83e1", "83n0", "83l3")
    ):
        is_go_s = "legion go s" in id_blob or "83n0" in id_blob or "83l3" in id_blob
        disp = "Lenovo Legion Go S" if is_go_s else "Lenovo Legion Go"
        legion_wh: float | None = BATTERY_WH_LEGION_GO_S if is_go_s else BATTERY_WH_LEGION_GO_83E1
        return HandheldProfile(
            family_id="lenovo_legion_go",
            display_name=disp,
            vendor="Lenovo",
            oem_control_app="Legion Space",
            oem_profile_globs=_LENOVO_LEGION_SPACE_PROFILE_GLOBS,
            has_microsd_thermal_advisory=False,
            supports_xbox_fse_native=False,
            nominal_battery_wh=legion_wh,
            notes="Lenovo Legion Space user profile discovery enabled with zero driver or firmware writes.",
        )

    # 6. MSI Claw (Claw A1M / Claw 8 AI+ / Claw 7 AI+)
    is_msi = "micro-star" in id_blob or _contains_token(id_blob, "msi")
    has_claw_token = (
        "claw" in id_blob
        or _contains_token(id_blob, "a1m")
        or _contains_token(id_blob, "a2vm")
        or "8 ai+" in id_blob
        or "7 ai+" in id_blob
    )
    if (is_msi and has_claw_token) or ("msi claw" in id_blob):
        is_7_ai = "7 ai+" in id_blob
        is_8_ai = "8 ai+" in id_blob or (_contains_token(id_blob, "a2vm") and not is_7_ai)
        if is_8_ai:
            disp_claw = "MSI Claw 8 AI+"
            claw_wh: float | None = BATTERY_WH_MSI_CLAW_8_AI_PLUS
        elif is_7_ai:
            disp_claw = "MSI Claw 7 AI+"
            claw_wh = BATTERY_WH_MSI_CLAW_7_AI_PLUS
        elif _contains_token(id_blob, "a1m"):
            disp_claw = "MSI Claw A1M"
            claw_wh = BATTERY_WH_MSI_CLAW_A1M
        else:
            disp_claw = "MSI Claw"
            claw_wh = BATTERY_WH_MSI_CLAW_A1M
        gpu_note = (
            f"Intel Arc GPU ({gpu}) inspected in read-only telemetry mode"
            if ("intel" in gpu_low or "arc" in gpu_low)
            else "Intel Arc read-only GPU telemetry supported"
        )
        return HandheldProfile(
            family_id="msi_claw",
            display_name=disp_claw,
            vendor="MSI",
            oem_control_app="MSI Center M",
            oem_profile_globs=_MSI_CENTER_M_PROFILE_GLOBS,
            has_microsd_thermal_advisory=False,
            supports_xbox_fse_native=False,
            nominal_battery_wh=claw_wh,
            notes=f"{gpu_note}; MSI Center M user profile discovery enabled.",
        )

    # 7. Valve Steam Deck running Windows (Jupiter LCD / Galileo OLED)
    is_valve = "valve" in id_blob
    is_deck_board = _contains_token(id_blob, "jupiter") or _contains_token(id_blob, "galileo")
    if "steam deck" in id_blob or (is_valve and is_deck_board) or (
        not mfg_low and board.lower() in ("jupiter", "galileo")
    ):
        is_oled = _contains_token(id_blob, "galileo")
        deck_disp = "Valve Steam Deck OLED (Windows)" if is_oled else "Valve Steam Deck (Windows)"
        deck_wh = BATTERY_WH_STEAM_DECK_GALILEO if is_oled else BATTERY_WH_STEAM_DECK_JUPITER
        return HandheldProfile(
            family_id="steam_deck_windows",
            display_name=deck_disp,
            vendor="Valve",
            oem_control_app="",
            oem_profile_globs=(),
            has_microsd_thermal_advisory=False,
            supports_xbox_fse_native=False,
            nominal_battery_wh=deck_wh,
            notes="Windows on Steam Deck detected; OEM control suite checks skipped cleanly in favor of Steam Input.",
        )

    # 8. Generic Windows 11 Handheld / Gaming PC fallback
    clean_mdl = "" if mdl.lower() in _GENERIC_PLACEHOLDER_MODELS else mdl
    clean_mfg = "" if mfg.lower() in _GENERIC_PLACEHOLDER_MODELS else mfg
    if clean_mfg and clean_mdl:
        if clean_mdl.lower().startswith(clean_mfg.lower()):
            generic_disp = clean_mdl
        else:
            generic_disp = f"{clean_mfg} {clean_mdl}"
    elif clean_mdl:
        generic_disp = clean_mdl
    else:
        generic_disp = "Generic Windows 11 Handheld / Gaming PC"

    vendor_out = clean_mfg or "Generic"
    gpu_detail = f" ({gpu} read-only telemetry)" if gpu else ""
    return HandheldProfile(
        family_id="generic_windows_handheld",
        display_name=generic_disp,
        vendor=vendor_out,
        oem_control_app="",
        oem_profile_globs=(),
        has_microsd_thermal_advisory=False,
        supports_xbox_fse_native=False,
        nominal_battery_wh=None,
        notes=f"Standard Windows storage, save backup, and Steam/mod management active{gpu_detail}; OEM suite optional.",
    )


def parse_handheld_profile_json(payload: str) -> HandheldProfile:
    """Parse JSON output from handheld SMBIOS/WMI query into a ``HandheldProfile``."""
    cleaned = strip_powershell_clixml(payload or "").strip()
    raw = json.loads(cleaned) if cleaned else {}
    if not isinstance(raw, dict):
        return classify_handheld_profile()
    ram_bytes = int(raw.get("total_ram_bytes") or 0)
    if ram_bytes <= 0 and raw.get("total_ram_gb"):
        ram_bytes = int(float(raw["total_ram_gb"]) * (1024**3))
    return classify_handheld_profile(
        manufacturer=str(raw.get("manufacturer") or ""),
        model=str(raw.get("model") or ""),
        baseboard_product=str(raw.get("baseboard_product") or ""),
        bios_version=str(raw.get("bios_version") or ""),
        gpu_name=str(raw.get("gpu_name") or ""),
        total_ram_bytes=ram_bytes,
        system_family=str(raw.get("system_family") or ""),
    )


def detect_handheld_profile(transport: HandheldTransport, *, timeout: int = 20) -> HandheldProfile:
    """Query SMBIOS, baseboard, BIOS, and GPU classes in read-only mode to classify the target device."""
    ps = r"""
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'SilentlyContinue'
$cs = Get-CimInstance Win32_ComputerSystem | Select-Object -First 1
$bb = Get-CimInstance Win32_BaseBoard | Select-Object -First 1
$bios = Get-CimInstance Win32_BIOS | Select-Object -First 1
$gpu = Get-CimInstance Win32_VideoController | Select-Object -First 1
@{
    manufacturer = if ($cs) { [string]$cs.Manufacturer } else { '' }
    model = if ($cs) { [string]$cs.Model } else { '' }
    system_family = if ($cs) { [string]$cs.SystemFamily } else { '' }
    baseboard_product = if ($bb) { [string]$bb.Product } else { '' }
    bios_version = if ($bios) { [string]$bios.SMBIOSBIOSVersion } else { '' }
    gpu_name = if ($gpu) { [string]$gpu.Name } else { '' }
    total_ram_bytes = if ($cs -and $cs.TotalPhysicalMemory) { [int64]$cs.TotalPhysicalMemory } else { 0 }
} | ConvertTo-Json -Compress
"""
    res = transport.run_powershell(ps, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return classify_handheld_profile()
    try:
        return parse_handheld_profile_json(res.stdout)
    except (ValueError, TypeError):
        return classify_handheld_profile()
