"""Read system power profiles and reuse the installed fixed-preset helper."""
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess

from gi.repository import Gio, GLib


POWER_HELPER = Path("/usr/local/libexec/energy-tray-helper")
POWER_PROFILE_LABELS = {
    "performance": "Prestazioni",
    "ultra": "Ultra risparmio",
    "balanced": "Bilanciato",
    "power-saver": "Risparmio standard",
}


@dataclass(frozen=True)
class PowerState:
    profile: str
    available_profiles: tuple[str, ...]
    max_ghz: float | None
    turbo: bool | None
    helper_available: bool


def read_power_state(
    cpufreq_path: Path = Path("/sys/devices/system/cpu/cpufreq"),
    helper_path: Path = POWER_HELPER,
) -> PowerState:
    profile, available = "unknown", ()
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        properties = connection.call_sync(
            "net.hadess.PowerProfiles", "/net/hadess/PowerProfiles",
            "org.freedesktop.DBus.Properties", "GetAll",
            GLib.Variant("(s)", ("net.hadess.PowerProfiles",)),
            None, Gio.DBusCallFlags.NONE, 2000, None,
        ).unpack()[0]
        profile = properties["ActiveProfile"]
        available = tuple(p["Profile"] for p in properties["Profiles"])
    except Exception:
        pass

    maxima, boosts, efficient = [], [], True
    policies = sorted(cpufreq_path.glob("policy[0-9]*"))
    try:
        global_boost = cpufreq_path / "boost"
        if global_boost.exists():
            boosts.append(global_boost.read_text().strip() != "0")
        for policy in policies:
            maxima.append(int((policy / "scaling_max_freq").read_text()))
            if (policy / "boost").exists():
                boosts.append((policy / "boost").read_text().strip() != "0")
            efficient = efficient and (policy / "scaling_governor").read_text().strip() == "powersave"
            epp = policy / "energy_performance_preference"
            if epp.exists():
                efficient = efficient and epp.read_text().strip() == "power"
    except (OSError, ValueError):
        maxima, boosts, efficient = [], [], False
    turbo = any(boosts) if boosts else None
    maximum = max(maxima) / 1e6 if maxima else None
    if profile == "power-saver" and maximum is not None and maximum <= 1.6 and turbo is False and efficient:
        profile = "ultra"
    return PowerState(profile, available, maximum, turbo, helper_path.is_file())


def set_power_profile(profile: str, helper_path: Path = POWER_HELPER) -> None:
    if profile not in (*POWER_PROFILE_LABELS, "restore"):
        raise ValueError("Profilo energetico non valido")
    if helper_path.is_file():
        command = ["/usr/bin/pkexec", str(helper_path), profile]
    elif profile in ("ultra", "restore"):
        raise RuntimeError("Ultra risparmio non è disponibile su questo sistema.")
    else:
        command = ["/usr/bin/powerprofilesctl", "set", profile]
    result = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if result.returncode:
        message = result.stderr.strip() or "Operazione annullata o non autorizzata."
        try:
            message = json.loads(message)["error"]
        except (ValueError, KeyError, TypeError):
            pass
        raise RuntimeError(message)
