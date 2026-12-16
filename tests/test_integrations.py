import struct
import zlib

from anyprint.integrations import (
    THREE_W_BODY_OFFSET,
    THREE_W_MAGIC,
    build_minimover_print_command,
    extract_gcode_target_temperature,
    parse_minimover_query_status,
    parse_minimover_status,
    verify_3w_file,
)


def test_build_print_command_uses_print_flag_and_flushes_output() -> None:
    program, args = build_minimover_print_command(
        "/opt/miniMover/minimover",
        "/dev/ttyACM0",
        "/tmp/job.3w",
        "/usr/bin/stdbuf",
    )

    assert program == "/usr/bin/stdbuf"
    assert args == [
        "-oL",
        "/opt/miniMover/minimover",
        "-d",
        "/dev/ttyACM0",
        "-p",
        "/tmp/job.3w",
    ]


def test_parse_full_minimover_status_line() -> None:
    status = parse_minimover_status("S: Printing, temp: 201 C / 205 C Job: 42 % 18 m 25 m")

    assert status is not None
    assert status.state == "Printing"
    assert status.extruder_temperature == 201
    assert status.target_extruder_temperature == 205
    assert status.progress_percent == 42
    assert status.elapsed_minutes == 18
    assert status.remaining_minutes == 25


def test_parse_status_without_temperature_or_progress() -> None:
    status = parse_minimover_status("S: Connecting")

    assert status is not None
    assert status.state == "Connecting"
    assert status.extruder_temperature is None
    assert status.progress_percent is None


def test_unknown_remaining_time_is_not_reported_as_negative_minutes() -> None:
    status = parse_minimover_status("S: Printing, temp: 200 C / 205 C Job: 50 % 10 m -1 m")

    assert status is not None
    assert status.progress_percent == 50
    assert status.elapsed_minutes == 10
    assert status.remaining_minutes is None


def test_ignore_non_status_output() -> None:
    assert parse_minimover_status("uploading file to printer") is None


def test_query_status_detects_active_print_and_telemetry() -> None:
    snapshot = parse_minimover_query_status(
        "Printer status: 42 % 18 m 25 m\n"
        "Extruder temp: 201 C, target temp: 205 C\n"
        "Status: (9502, 0) Printing\n"
    )

    assert snapshot is not None
    assert snapshot.job_active
    assert snapshot.state_code == 9502
    assert snapshot.telemetry.progress_percent == 42
    assert snapshot.telemetry.extruder_temperature == 201
    assert snapshot.telemetry.target_extruder_temperature == 205


def test_query_status_does_not_treat_idle_printer_as_printing() -> None:
    snapshot = parse_minimover_query_status(
        "Printer status: No job running\nStatus: (9511, 0) No job running\n"
    )

    assert snapshot is not None
    assert not snapshot.job_active
    assert snapshot.telemetry.progress_percent is None


def test_query_status_recognizes_paused_job_as_active() -> None:
    snapshot = parse_minimover_query_status("Status: (9601, 0) Paused\n")

    assert snapshot is not None
    assert snapshot.job_active


def test_query_status_does_not_confuse_stopped_state_with_active_print() -> None:
    snapshot = parse_minimover_query_status(
        "Printer status: 42 % 18 m 25 m\nStatus: (9512, 0) Stopped\n"
    )

    assert snapshot is not None
    assert not snapshot.job_active


def test_extract_gcode_target_temperature_prefers_first_m109_target(tmp_path) -> None:
    gcode = tmp_path / "job.gcode"
    gcode.write_text(
        "; M109 S999 is a comment\nM140 S80\nM104 S180\nM109 T0 S205.5\nM104 S0\n",
        encoding="utf-8",
    )

    assert extract_gcode_target_temperature(gcode) == 206


def test_extract_gcode_target_temperature_falls_back_to_positive_m104(tmp_path) -> None:
    gcode = tmp_path / "job.gcode"
    gcode.write_text("M109 S0\nM104 S195\nM104 S0\n", encoding="utf-8")

    assert extract_gcode_target_temperature(gcode) == 195


def test_verify_3w_file_checks_header_alignment_and_crc(tmp_path) -> None:
    output = tmp_path / "test.3w"
    body = b"\x10" * 16
    header = bytearray(THREE_W_BODY_OFFSET)
    header[: len(THREE_W_MAGIC)] = THREE_W_MAGIC
    struct.pack_into(">I", header, 0x30, zlib.crc32(body))
    output.write_bytes(header + body)

    assert verify_3w_file(output)

    invalid_crc = bytearray(header)
    struct.pack_into(">I", invalid_crc, 0x30, zlib.crc32(body) ^ 1)
    output.write_bytes(invalid_crc + body)
    assert not verify_3w_file(output)

    output.write_bytes(header + b"\x10" * 17)
    assert not verify_3w_file(output)
