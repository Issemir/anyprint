import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, QProcess, QSettings, QTimer
from PySide6.QtWidgets import QApplication, QLabel

from anyprint import app as app_module
from anyprint.app import AnyPrintWindow
from anyprint.integrations import MiniMoverPrinterSnapshot, PrintTelemetry

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class FakePrinterProcess:
    def __init__(self) -> None:
        self.started: tuple[str, list[str]] | None = None

    def state(self) -> QProcess.ProcessState:
        return QProcess.ProcessState.NotRunning

    def start(self, program: str, arguments: list[str]) -> None:
        self.started = (program, arguments)


def test_send_to_printer_converts_gcode_before_starting_minimover(tmp_path, monkeypatch) -> None:
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        str(tmp_path / "settings"),
    )
    settings = QSettings("AnyPrint", "AnyPrint")
    settings.setValue(
        "converter",
        "/opt/Cura-to-XYZ-Da-Vinci-Jr-1.0/gcode_to_3w.py",
    )
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("AnyPrint workflow test")
    window = AnyPrintWindow()
    window._closing = True
    errors = []
    window._show_error = errors.append
    assert window.settings_dialog.isAncestorOf(window.converter_path)
    assert not window.pipeline_panel.isAncestorOf(window.converter_path)
    bundled_converter = Path(app_module.__file__).parent / "vendor" / "gcode_to_3w.py"
    assert window.converter_path.text() == str(bundled_converter)
    saved_converter = window.converter_path.text()
    window.converter_path.setText(str(tmp_path / "unsaved.py"))
    window._discard_settings()
    assert window.converter_path.text() == saved_converter

    gcode_file = tmp_path / "job.gcode"
    gcode_file.write_text("M104 S180\nM109 S205\nG1 X1 Y1\n")
    converter = tmp_path / "converter.py"
    converter.write_text(
        "import pathlib, sys\npathlib.Path(sys.argv[2]).write_bytes(b'converted')\n"
    )

    fake_printer = FakePrinterProcess()
    window.printer_process = fake_printer
    window.gcode_path = str(gcode_file)
    window.gcode_display.setText(str(gcode_file))
    window.converter_path.setText(str(converter))
    window.minimover_path.setText(sys.executable)
    window.port.setEditText("/dev/ttyACM0")
    window.print_button.setEnabled(True)
    monkeypatch.setattr(app_module, "verify_3w_file", lambda _path: True)

    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.setInterval(10000)
    timeout.timeout.connect(loop.quit)
    window.converter_process.finished.connect(loop.quit)

    window._convert_and_print()
    timeout.start()
    loop.exec()
    timeout.stop()

    assert not errors
    assert fake_printer.started is not None
    _program, arguments = fake_printer.started
    assert "-p" in arguments
    assert arguments[-1] == str(gcode_file.with_suffix(".3w"))
    assert gcode_file.with_suffix(".3w").is_file()
    assert window._pending_print_target_temperature == 205

    window._printer_started()
    assert json.loads(window.widget_status_json())["active"]
    restarted_window = AnyPrintWindow()
    restarted_window.port.setEditText("/dev/ttyACM0")
    restarted_snapshot = MiniMoverPrinterSnapshot(
        PrintTelemetry(state="Printing", extruder_temperature=201),
        state_code=9502,
        substate_code=0,
        job_active=True,
    )
    monkeypatch.setattr(
        app_module,
        "parse_minimover_query_status",
        lambda _output: restarted_snapshot,
    )
    monkeypatch.setattr(restarted_window, "_read_status_probe_output", lambda: None)
    restarted_window._status_probe_finished(0, QProcess.ExitStatus.NormalExit)

    assert restarted_window.temperature_value.text() == "201 / 205 °C"
    assert restarted_window.temperature_detail.text() == "Actual / cached G-code target"
    widget_status = json.loads(restarted_window.widget_status_json())
    assert widget_status["active"]
    assert widget_status["temperature"] == "201 / 205 °C"
    assert widget_status["progress_percent"] is None

    idle_snapshot = MiniMoverPrinterSnapshot(
        PrintTelemetry(state="No job running"),
        state_code=9511,
        substate_code=0,
        job_active=False,
    )
    monkeypatch.setattr(
        app_module,
        "parse_minimover_query_status",
        lambda _output: idle_snapshot,
    )
    restarted_window._status_probe_finished(0, QProcess.ExitStatus.NormalExit)
    assert restarted_window.settings.value("current_print_port") is None
    assert restarted_window.settings.value("current_print_target_temperature") is None
    assert not json.loads(restarted_window.widget_status_json())["active"]

    restarted_window._closing = True
    restarted_window.status_poll_timer.stop()


def test_closing_during_active_print_hands_off_monitor_settings(tmp_path) -> None:
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        str(tmp_path / "settings"),
    )
    _application = QApplication.instance() or QApplication([])
    window = AnyPrintWindow()
    minimover = tmp_path / "minimover"
    minimover.touch()
    window._active_print_detected = True
    window.minimover_path.setText(str(minimover))
    window.port.setEditText("/dev/ttyACM0")

    class CloseEvent:
        accepted = False

        def accept(self) -> None:
            self.accepted = True

    event = CloseEvent()
    window.closeEvent(event)

    assert event.accepted
    assert window._handoff_to_monitor
    assert window._handoff_minimover == str(minimover)
    assert window._handoff_port == "/dev/ttyACM0"


def test_print_overview_can_be_reopened_while_status_polling_continues(
    tmp_path, monkeypatch
) -> None:
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        str(tmp_path / "settings"),
    )
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("AnyPrint overview test")
    window = AnyPrintWindow()

    labels = [label.text() for label in window.findChildren(QLabel)]
    assert window.settings_dialog.width() >= 850
    assert "2  Convert & Print" in labels
    assert "Convert & Print" in labels
    assert window.return_to_workflow.text() == "Back to printing"
    assert window.print_overview_button.text() == "Print Overview"

    snapshots = iter(
        (
            MiniMoverPrinterSnapshot(
                PrintTelemetry(
                    state="Printing",
                    extruder_temperature=200,
                    target_extruder_temperature=205,
                    progress_percent=42,
                    elapsed_minutes=18,
                    remaining_minutes=25,
                ),
                state_code=9502,
                substate_code=0,
                job_active=True,
            ),
            MiniMoverPrinterSnapshot(
                PrintTelemetry(
                    state="Printing",
                    extruder_temperature=201,
                    target_extruder_temperature=205,
                    progress_percent=44,
                    elapsed_minutes=79,
                    remaining_minutes=24,
                ),
                state_code=9502,
                substate_code=0,
                job_active=True,
            ),
        )
    )
    monkeypatch.setattr(
        app_module,
        "parse_minimover_query_status",
        lambda _output: next(snapshots),
    )
    monkeypatch.setattr(window, "_read_status_probe_output", lambda: None)

    window._status_probe_finished(0, QProcess.ExitStatus.NormalExit)
    assert window.title_label.text() == "Print Overview"
    assert window.status_poll_timer.isActive()
    widget_status = json.loads(window.widget_status_json())
    assert widget_status["active"]
    assert widget_status["progress_percent"] == 42
    assert window.elapsed_value.text() == "18 min"
    assert window.remaining_value.text() == "25 min"
    assert window.finish_detail.text() == "Estimated local time"

    window._exit_observation_mode()
    assert window.status_poll_timer.isActive()
    assert not window.print_overview_button.isHidden()

    window._status_probe_finished(0, QProcess.ExitStatus.NormalExit)
    assert window.elapsed_value.text() == "1 h 19 min"
    assert window.elapsed_detail.text() == "Printer-reported · 1 h 43 min total"
    assert window.remaining_value.text() == "24 min"
    assert not window.print_overview_button.isHidden()

    window.print_overview_button.click()
    assert window.title_label.text() == "Print Overview"
    assert window._observation_mode

    window._closing = True
    window.status_poll_timer.stop()


def test_temperature_display_omits_missing_or_zero_target(tmp_path) -> None:
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        str(tmp_path / "settings"),
    )
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("AnyPrint temperature display test")
    window = AnyPrintWindow()

    for target_temperature in (None, 0):
        window._display_telemetry(
            PrintTelemetry(
                state="Printing",
                extruder_temperature=201,
                target_extruder_temperature=target_temperature,
            )
        )
        assert window.temperature_value.text() == "201 °C"
        assert window.temperature_detail.text() == "Current temperature"

    window._closing = True
    window.status_poll_timer.stop()
