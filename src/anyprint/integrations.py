"""Helpers for interacting with external printing tools."""

from __future__ import annotations

import re
import shutil
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

THREE_W_BODY_OFFSET = 0x2000
THREE_W_MAGIC = b"3DPFNKG13WTW"


@dataclass(frozen=True)
class PrintTelemetry:
    state: str
    extruder_temperature: int | None = None
    target_extruder_temperature: int | None = None
    progress_percent: int | None = None
    elapsed_minutes: int | None = None
    remaining_minutes: int | None = None


@dataclass(frozen=True)
class MiniMoverPrinterSnapshot:
    telemetry: PrintTelemetry
    state_code: int
    substate_code: int
    job_active: bool


_STATUS_RE = re.compile(
    r"^S:\s*(?P<state>[^,\r\n]+)"
    r"(?:,\s*temp:\s*(?P<actual>\d+)\s*C\s*/\s*(?P<target>\d+)\s*C)?"
    r"(?:\s+Job:\s*(?P<progress>\d+)\s*%\s*(?P<elapsed>\d+)\s*m\s*(?P<remaining>-?\d+)\s*m)?"
)
_QUERY_STATE_RE = re.compile(r"^Status:\s*\((\d+),\s*(\d+)\)\s*(.*)$", re.MULTILINE)
_QUERY_PROGRESS_RE = re.compile(
    r"^Printer status:\s*(\d+)\s*%\s*(\d+)\s*m\s*(-?\d+)\s*m\s*$",
    re.MULTILINE,
)
_QUERY_TEMPERATURE_RE = re.compile(
    r"^Extruder temp:\s*(\d+)\s*C(?:,\s*\d+\s*C)?,\s*target temp:\s*(\d+)\s*C\s*$",
    re.MULTILINE,
)
_GCODE_HEATER_COMMAND_RE = re.compile(
    r"^\s*(?:N\d+\s+)?M(?P<command>104|109)(?=\s|$)(?P<parameters>.*)$",
    re.IGNORECASE,
)
_GCODE_TEMPERATURE_RE = re.compile(
    r"(?:^|\s)S(?P<temperature>[+-]?(?:\d+(?:\.\d*)?|\.\d+))(?=\s|$)",
    re.IGNORECASE,
)
_ACTIVE_PRINT_STATES = {
    9500,  # initial
    9501,  # heating
    9502,  # printing
    9505,  # in progress
    9506,  # cooling
    9507,  # cooling
    9508,  # ending process
    9520,  # file check
    9601,  # paused
    9602,  # cancelling
}
_INACTIVE_PRINTER_STATES = {
    9503,  # calibrating
    9504,  # calibration complete
    9509,  # ending process complete
    9510,  # job done
    9511,  # no job
    9512,  # stopped
    9513,  # load filament
    9514,  # unload filament
    9515,  # auto calibration
    9516,  # jog mode
    9517,  # fatal error
    9530,
    9531,
    9532,
    9533,
    9534,
    9535,
    9536,
    9537,
    9538,
    9539,
    9540,
    9800,
    9801,
}


def parse_minimover_status(line: str) -> PrintTelemetry | None:
    """Parse one MiniMover monitor status line, leaving unavailable fields unset."""
    match = _STATUS_RE.match(line.strip())
    if match is None:
        return None

    values = match.groupdict()
    return PrintTelemetry(
        state=values["state"].strip(),
        extruder_temperature=int(values["actual"]) if values["actual"] else None,
        target_extruder_temperature=int(values["target"]) if values["target"] else None,
        progress_percent=int(values["progress"]) if values["progress"] else None,
        elapsed_minutes=int(values["elapsed"]) if values["elapsed"] else None,
        remaining_minutes=(
            int(values["remaining"])
            if values["remaining"] and int(values["remaining"]) >= 0
            else None
        ),
    )


def parse_minimover_query_status(output: str) -> MiniMoverPrinterSnapshot | None:
    """Parse MiniMover's one-shot ``-s`` output and identify active print states."""
    state_match = _QUERY_STATE_RE.search(output)
    if state_match is None:
        return None

    state_code = int(state_match.group(1))
    substate_code = int(state_match.group(2))
    state = state_match.group(3).strip() or f"Printer state {state_code}"

    progress_match = _QUERY_PROGRESS_RE.search(output)
    temperature_match = _QUERY_TEMPERATURE_RE.search(output)
    progress = int(progress_match.group(1)) if progress_match else None
    elapsed = int(progress_match.group(2)) if progress_match else None
    remaining = int(progress_match.group(3)) if progress_match else None
    actual_temp = int(temperature_match.group(1)) if temperature_match else None
    target_temp = int(temperature_match.group(2)) if temperature_match else None

    job_active = state_code in _ACTIVE_PRINT_STATES
    if not job_active and state_code not in _INACTIVE_PRINTER_STATES:
        job_active = any(value and value > 0 for value in (progress, elapsed, remaining))

    return MiniMoverPrinterSnapshot(
        telemetry=PrintTelemetry(
            state=state,
            extruder_temperature=actual_temp,
            target_extruder_temperature=target_temp,
            progress_percent=progress,
            elapsed_minutes=elapsed,
            remaining_minutes=remaining if remaining is not None and remaining >= 0 else None,
        ),
        state_code=state_code,
        substate_code=substate_code,
        job_active=job_active,
    )


def discover_tool(candidates: tuple[str, ...]) -> str:
    """Return the first executable candidate found on PATH or as a file."""
    for candidate in candidates:
        located = shutil.which(candidate)
        if located:
            return located
        path = Path(candidate).expanduser()
        if path.is_file():
            return str(path)
    return ""


def discover_serial_ports() -> list[str]:
    """Find stable serial aliases first, then common USB serial device paths."""
    by_id = sorted(Path("/dev/serial/by-id").glob("*"))
    usb_ports = sorted(Path("/dev").glob("ttyACM*")) + sorted(Path("/dev").glob("ttyUSB*"))
    return [str(path) for path in by_id + usb_ports if path.exists()]


def build_minimover_print_command(
    minimover: str,
    port: str,
    three_w_path: str,
    stdbuf: str | None = None,
) -> tuple[str, list[str]]:
    """Build the MiniMover command that starts a print and streams status."""
    command = [minimover, "-d", port, "-p", three_w_path]
    if stdbuf:
        return stdbuf, ["-oL", *command]
    return minimover, command[1:]


def extract_gcode_target_temperature(gcode_path: str | Path) -> int | None:
    """Return the first positive M109 target, or M104 target if no M109 is present."""
    first_m109_target = None
    first_m104_target = None
    with Path(gcode_path).open("r", encoding="utf-8-sig", errors="replace") as gcode_file:
        for line in gcode_file:
            command_match = _GCODE_HEATER_COMMAND_RE.match(line.split(";", 1)[0])
            if command_match is None:
                continue
            temperature_match = _GCODE_TEMPERATURE_RE.search(command_match.group("parameters"))
            if temperature_match is None:
                continue
            temperature = round(float(temperature_match.group("temperature")))
            if temperature <= 0:
                continue

            if command_match.group("command") == "109" and first_m109_target is None:
                first_m109_target = temperature
            elif command_match.group("command") == "104" and first_m104_target is None:
                first_m104_target = temperature

    return first_m109_target if first_m109_target is not None else first_m104_target


def verify_3w_file(path: str | Path) -> bool:
    """Check the XYZ v5 magic, body alignment, and CRC before offering a print."""
    data = Path(path).read_bytes()
    if len(data) < THREE_W_BODY_OFFSET or not data.startswith(THREE_W_MAGIC):
        return False
    body = data[THREE_W_BODY_OFFSET:]
    if len(body) % 16:
        return False
    stored_crc = struct.unpack_from(">I", data, 0x30)[0]
    return zlib.crc32(body) & 0xFFFFFFFF == stored_crc
