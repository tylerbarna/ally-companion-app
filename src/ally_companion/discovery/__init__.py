"""Dynamic device and handheld hardware discovery."""

from .hardware import HardwareProfile, detect_hardware_profile, parse_wmi_hardware_json
from .paths import DiscoveredEnvironment, discover_environment

__all__ = [
    "DiscoveredEnvironment",
    "HardwareProfile",
    "detect_hardware_profile",
    "discover_environment",
    "parse_wmi_hardware_json",
]
