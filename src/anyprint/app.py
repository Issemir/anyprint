"""AnyPrint desktop workflow."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QProcess, QSettings, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from anyprint.integrations import (
    PrintTelemetry,
    build_minimover_print_command,
    discover_serial_ports,
    discover_tool,
    extract_gcode_target_temperature,
    parse_minimover_query_status,
    parse_minimover_status,
    verify_3w_file,
)
from anyprint.widget_service import PrintStatusService, stop_background_monitor


def _format_duration(minutes: int) -> str:
    hours, remaining_minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {remaining_minutes:02d} min"
    return f"{remaining_minutes} min"


class AnyPrintWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.settings = QSettings("AnyPrint", "AnyPrint")
        self.converter_process = QProcess(self)
        self.converter_process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.printer_process = QProcess(self)
        self.printer_process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.printer_process.readyReadStandardOutput.connect(self._read_printer_output)
        self.printer_process.started.connect(self._printer_started)
        self.printer_process.finished.connect(self._printer_finished)
        self.printer_process.errorOccurred.connect(self._printer_process_error)
        self.converter_process.readyReadStandardOutput.connect(self._read_converter_output)
        self.converter_process.finished.connect(self._converter_finished)
        self.converter_process.errorOccurred.connect(self._converter_process_error)
        self._converter_output_buffer = ""
        self._printer_output_buffer = ""
        self._print_after_conversion = False
        self._pending_print_port = ""
        self._pending_print_target_temperature: int | None = None
        self._closing = False
        self._observation_mode = False
        self._observation_dismissed = False
        self._active_print_detected = False
        self._handoff_to_monitor = False
        self._handoff_port = ""
        self._handoff_minimover = ""
        self._widget_status: dict[str, object] = {
            "active": False,
            "updated_at": int(datetime.now().timestamp() * 1000),
            "state": "Not connected",
            "temperature": "—",
            "progress_percent": None,
            "elapsed": None,
            "remaining": None,
            "finish_time": None,
        }
        self._status_probe_output = ""
        self._status_probe_timed_out = False
        self.status_process = QProcess(self)
        self.status_process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.status_process.setStandardInputFile("/dev/null")
        self.status_process.readyReadStandardOutput.connect(self._read_status_probe_output)
        self.status_process.finished.connect(self._status_probe_finished)
        self.status_process.errorOccurred.connect(self._status_probe_error)
        self.status_probe_timeout = QTimer(self)
        self.status_probe_timeout.setSingleShot(True)
        self.status_probe_timeout.setInterval(10000)
        self.status_probe_timeout.timeout.connect(self._status_probe_timed_out_handler)
        self.status_poll_timer = QTimer(self)
        self.status_poll_timer.setInterval(5000)
        self.status_poll_timer.timeout.connect(self._probe_printer_status)
        self.gcode_path = ""
        self.three_w_path = ""
        self._build_ui()
        self._build_settings_dialog()
        self._restore_settings()
        self._refresh_ports()
        QTimer.singleShot(0, self._probe_printer_status)

    def _build_ui(self) -> None:
        self.setWindowTitle("AnyPrint")
        self.resize(900, 640)

        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        top_bar = QHBoxLayout()
        self.title_label = QLabel("AnyPrint")
        self.title_label.setObjectName("title")
        top_bar.addWidget(self.title_label)
        top_bar.addStretch(1)
        self.print_overview_button = QPushButton("Print Overview")
        self.print_overview_button.clicked.connect(self._show_print_overview)
        self.print_overview_button.hide()
        top_bar.addWidget(self.print_overview_button)
        self.settings_button = QPushButton("Settings")
        self.settings_button.clicked.connect(self._open_settings)
        top_bar.addWidget(self.settings_button)
        layout.addLayout(top_bar)

        self.subtitle_label = QLabel(
            "Prepare in Cura, then select G-code and send it to your da Vinci Jr."
        )
        self.subtitle_label.setObjectName("subtitle")
        layout.addWidget(self.subtitle_label)

        self.steps_panel = QWidget()
        steps = QHBoxLayout(self.steps_panel)
        for text in ("1  Prepare", "2  Convert & Print"):
            label = QLabel(text)
            label.setObjectName("step")
            steps.addWidget(label)
        layout.addWidget(self.steps_panel)

        self.preparation_panel = QFrame()
        self.preparation_panel.setObjectName("card")
        prep_layout = QVBoxLayout(self.preparation_panel)
        prep_head = QLabel("Prepare your model")
        prep_head.setObjectName("sectionTitle")
        prep_layout.addWidget(prep_head)
        prep_layout.addWidget(
            QLabel("Use Cura for model viewing, positioning, supports, settings, and slicing.")
        )
        model_row = QHBoxLayout()
        self.model_path = QLineEdit()
        self.model_path.setReadOnly(True)
        self.model_path.setPlaceholderText("Optional: choose a model to open in Cura")
        model_row.addWidget(self.model_path)
        choose_model = QPushButton("Choose model…")
        choose_model.clicked.connect(self._choose_model)
        model_row.addWidget(choose_model)
        prep_layout.addLayout(model_row)

        self.launch_cura = QPushButton("Launch Cura")
        self.launch_cura.clicked.connect(self._launch_cura)
        prep_layout.addWidget(self.launch_cura, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.preparation_panel)

        self.pipeline_panel = QFrame()
        self.pipeline_panel.setObjectName("card")
        pipeline_layout = QVBoxLayout(self.pipeline_panel)
        pipeline_head = QLabel("Convert & Print")
        pipeline_head.setObjectName("sectionTitle")
        pipeline_layout.addWidget(pipeline_head)
        pipeline_layout.addWidget(
            QLabel("Select Cura G-code and a printer. AnyPrint converts the file before sending.")
        )

        file_row = QHBoxLayout()
        self.gcode_display = QLineEdit()
        self.gcode_display.setReadOnly(True)
        self.gcode_display.setPlaceholderText("Select the G-code exported from Cura")
        file_row.addWidget(self.gcode_display)
        self.choose_gcode_button = QPushButton("Choose G-code…")
        self.choose_gcode_button.clicked.connect(self._choose_gcode)
        file_row.addWidget(self.choose_gcode_button)
        pipeline_layout.addLayout(file_row)

        port_row = QHBoxLayout()
        port_row.addWidget(QLabel("Printer"))
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        port_row.addWidget(self.port, 1)
        self.refresh_ports_button = QPushButton("Refresh")
        self.refresh_ports_button.clicked.connect(self._refresh_ports)
        port_row.addWidget(self.refresh_ports_button)
        pipeline_layout.addLayout(port_row)

        self.print_button = QPushButton("Send to printer")
        self.print_button.setEnabled(False)
        self.print_button.clicked.connect(self._convert_and_print)
        pipeline_layout.addWidget(self.print_button, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.pipeline_panel)

        monitor = QFrame()
        monitor.setObjectName("card")
        monitor_layout = QVBoxLayout(monitor)
        monitor_title = QLabel("Print Overview")
        monitor_title.setObjectName("sectionTitle")
        monitor_layout.addWidget(monitor_title)
        self.state_label = QLabel("Not connected")
        self.state_label.setObjectName("state")
        monitor_layout.addWidget(self.state_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("Progress not available")
        monitor_layout.addWidget(self.progress)

        metrics_layout = QHBoxLayout()
        metrics_layout.setContentsMargins(0, 0, 0, 0)
        metrics_layout.setSpacing(10)

        def add_metric(title: str) -> tuple[QLabel, QLabel]:
            card = QFrame()
            card.setObjectName("metricCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(12, 10, 12, 10)
            card_layout.setSpacing(4)
            label = QLabel(title)
            label.setObjectName("metricLabel")
            value = QLabel("—")
            value.setObjectName("metricValue")
            detail = QLabel("Waiting for printer data")
            detail.setObjectName("metricDetail")
            detail.setWordWrap(True)
            card_layout.addWidget(label)
            card_layout.addWidget(value)
            card_layout.addWidget(detail)
            metrics_layout.addWidget(card, 1)
            return value, detail

        self.temperature_value, self.temperature_detail = add_metric("Extruder")
        self.elapsed_value, self.elapsed_detail = add_metric("Elapsed")
        self.remaining_value, self.remaining_detail = add_metric("Remaining")
        self.finish_value, self.finish_detail = add_metric("Est. finish")
        monitor_layout.addLayout(metrics_layout)

        self.telemetry = QLabel("Metrics appear here when MiniMover reports them.")
        self.telemetry.setWordWrap(True)
        monitor_layout.addWidget(self.telemetry)
        self.log = QLabel("")
        self.log.setObjectName("log")
        self.log.setWordWrap(True)
        monitor_layout.addWidget(self.log)
        self.return_to_workflow = QPushButton("Back to printing")
        self.return_to_workflow.clicked.connect(self._exit_observation_mode)
        self.return_to_workflow.hide()
        monitor_layout.addWidget(self.return_to_workflow, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(monitor)
        layout.addStretch(1)

        self.setCentralWidget(root)
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background: #10151c; color: #e7edf5; font-size: 14px; }
            QLabel#title { font-size: 30px; font-weight: 700; }
            QLabel#subtitle { color: #aab8c8; }
            QLabel#step { background: #1b2835; border-radius: 12px; padding: 10px 14px; }
            QFrame#card { background: #18212c; border: 1px solid #293847; border-radius: 14px; }
            QLabel#sectionTitle { font-size: 18px; font-weight: 600; }
            QLabel#state { color: #81d4b0; font-size: 17px; font-weight: 600; }
            QFrame#metricCard { background: #101820; border: 1px solid #293847; border-radius: 10px; }
            QLabel#metricLabel { color: #aab8c8; font-size: 12px; font-weight: 600; }
            QLabel#metricValue { font-size: 20px; font-weight: 700; }
            QLabel#metricDetail { color: #8f9eae; font-size: 11px; }
            QLabel#log { color: #aab8c8; font-family: monospace; }
            QLineEdit, QComboBox { background: #0e141b; border: 1px solid #354657; border-radius: 7px; padding: 8px; }
            QPushButton { background: #3b82f6; border: none; border-radius: 8px; padding: 9px 14px; font-weight: 600; }
            QPushButton:hover { background: #5593ff; }
            QPushButton:disabled { background: #394553; color: #8995a2; }
            QProgressBar { background: #0e141b; border: 1px solid #354657; border-radius: 7px; height: 18px; text-align: center; }
            QProgressBar::chunk { background: #49c99a; border-radius: 6px; }
            """
        )

    def _build_settings_dialog(self) -> None:
        self.settings_dialog = QDialog(self)
        self.settings_dialog.setWindowTitle("AnyPrint settings")
        self.settings_dialog.setModal(True)
        dialog_layout = QVBoxLayout(self.settings_dialog)
        form = QFormLayout()

        self.cura_path = QLineEdit()
        self.cura_path.setPlaceholderText("Cura executable (detected automatically if available)")
        self.converter_path = QLineEdit()
        self.converter_path.setPlaceholderText("G-code converter script")
        self.minimover_path = QLineEdit()
        self.minimover_path.setPlaceholderText("MiniMover executable")

        for label, field, browse in (
            ("Cura executable", self.cura_path, self._browse_program),
            (
                "Converter script",
                self.converter_path,
                lambda field: self._browse_file(field, "Python script (*.py)"),
            ),
            (
                "MiniMover executable",
                self.minimover_path,
                lambda field: self._browse_file(field, "All files (*)"),
            ),
        ):
            row = QHBoxLayout()
            row.addWidget(field)
            browse_button = QPushButton("Browse…")
            browse_button.clicked.connect(lambda _checked=False, f=field, b=browse: b(f))
            row.addWidget(browse_button)
            form.addRow(label, row)

        dialog_layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save_settings)
        buttons.accepted.connect(self.settings_dialog.accept)
        buttons.rejected.connect(self._discard_settings)
        buttons.rejected.connect(self.settings_dialog.reject)
        dialog_layout.addWidget(buttons)
        self.settings_dialog.setMinimumWidth(850)
        self.settings_dialog.resize(900, self.settings_dialog.sizeHint().height())

    def _restore_settings(self) -> None:
        self.model_path.setText(self.settings.value("last_model", ""))
        self.cura_path.setText(
            discover_tool(
                (
                    self.settings.value("cura", ""),
                    "/opt/ultimaker-cura/AppRun",
                    "cura",
                    "/opt/ultimaker-cura/UltiMaker-Cura",
                )
            )
        )
        bundled_converter = Path(__file__).parent / "vendor" / "gcode_to_3w.py"
        configured_converter = Path(self.settings.value("converter", "")).expanduser()
        # Older releases stored this automatic /opt path as the converter default.
        previous_default = Path("/opt/Cura-to-XYZ-Da-Vinci-Jr-1.0/gcode_to_3w.py")
        if configured_converter.resolve() == previous_default.resolve():
            configured_converter = bundled_converter
        converter = configured_converter if configured_converter.is_file() else bundled_converter
        self.converter_path.setText(str(converter))
        self.minimover_path.setText(
            discover_tool(
                (
                    self.settings.value("minimover", ""),
                    "/opt/miniMover/miniMoverConsole/minimover",
                    "minimover",
                )
            )
        )
        self.gcode_path = self.settings.value("last_gcode", "")
        self.gcode_display.setText(self.gcode_path)
        self.print_button.setEnabled(Path(self.gcode_path).is_file())
        self.settings.setValue("cura", self.cura_path.text())
        self.settings.setValue("converter", self.converter_path.text())
        self.settings.setValue("minimover", self.minimover_path.text())

    def _open_settings(self) -> None:
        self.settings_dialog.exec()

    def _save_settings(self) -> None:
        self.settings.setValue("cura", self.cura_path.text().strip())
        self.settings.setValue("converter", self.converter_path.text().strip())
        self.settings.setValue("minimover", self.minimover_path.text().strip())

    def _discard_settings(self) -> None:
        self.cura_path.setText(self.settings.value("cura", ""))
        self.converter_path.setText(self.settings.value("converter", ""))
        self.minimover_path.setText(self.settings.value("minimover", ""))

    def _refresh_ports(self) -> None:
        current = self.port.currentText() or self.settings.value("serial_port", "/dev/ttyACM0")
        ports = discover_serial_ports()
        if "/dev/ttyACM0" not in ports and Path("/dev/ttyACM0").exists():
            ports.append("/dev/ttyACM0")
        self.port.clear()
        self.port.addItems(ports)
        self.port.setEditText(current)
        self.settings.setValue("serial_port", current)

    def _probe_printer_status(self) -> None:
        if (
            self._closing
            or self.status_process.state() != QProcess.ProcessState.NotRunning
            or self.printer_process.state() != QProcess.ProcessState.NotRunning
        ):
            return
        binary = self.minimover_path.text().strip()
        port = self.port.currentText().strip()
        if not binary or not Path(binary).is_file() or not port:
            if not self._observation_mode:
                self.state_label.setText("Printer status unavailable")
            return

        self._status_probe_output = ""
        self._status_probe_timed_out = False
        if not self._observation_mode:
            self.state_label.setText("Checking for an active print…")
        self.status_process.start(binary, ["-d", port, "-s"])
        self.status_probe_timeout.start()

    def _read_status_probe_output(self) -> None:
        self._status_probe_output += bytes(self.status_process.readAllStandardOutput()).decode(
            errors="replace"
        )

    def _status_probe_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        self.status_probe_timeout.stop()
        self._read_status_probe_output()
        if self._status_probe_timed_out or self._closing:
            return

        snapshot = parse_minimover_query_status(self._status_probe_output)
        if exit_code != 0 or snapshot is None:
            self.log.setText(self._status_probe_output.strip()[-1200:])
            if self._observation_mode:
                self.state_label.setText("Printer status unavailable — retrying")
            else:
                self.state_label.setText("Printer status unavailable")
            return

        self._active_print_detected = snapshot.job_active
        if snapshot.job_active:
            self._display_telemetry(snapshot.telemetry, use_cached_target=True)
            if not self.status_poll_timer.isActive():
                self.status_poll_timer.start()
            if self._observation_mode:
                return
            if self._observation_dismissed:
                self.print_overview_button.show()
            else:
                self._show_print_overview()
            return

        self._display_telemetry(snapshot.telemetry)
        self.print_overview_button.hide()
        self._clear_cached_print_target_temperature(self.port.currentText().strip())
        if self._observation_mode:
            self.status_poll_timer.stop()
            self.state_label.setText(
                "Print finished (printer-reported)"
                if snapshot.state_code == 9510
                else "No active print reported"
            )
        elif snapshot.state_code == 9511:
            self.state_label.setText("Printer idle")
        else:
            self.state_label.setText("No active print detected")
        self._publish_widget_status(snapshot.telemetry)

    def _status_probe_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self.status_probe_timeout.stop()
            if not self._observation_mode:
                self.state_label.setText("MiniMover status check could not start")

    def _status_probe_timed_out_handler(self) -> None:
        if self.status_process.state() == QProcess.ProcessState.NotRunning:
            return
        self._status_probe_timed_out = True
        self.status_process.kill()
        if not self._observation_mode:
            self.state_label.setText("Printer status check timed out")

    def _show_print_overview(self) -> None:
        if not self._active_print_detected:
            return
        self._observation_mode = True
        self.title_label.setText("Print Overview")
        self.subtitle_label.setText(
            f"An active print was detected on {self.port.currentText().strip()}."
        )
        self.steps_panel.hide()
        self.preparation_panel.hide()
        self.pipeline_panel.hide()
        self.print_overview_button.hide()
        self.return_to_workflow.show()
        self.status_poll_timer.start()

    def _exit_observation_mode(self) -> None:
        self._observation_mode = False
        self._observation_dismissed = True
        self.title_label.setText("AnyPrint")
        self.subtitle_label.setText(
            "Prepare in Cura, then select G-code and send it to your da Vinci Jr."
        )
        self.steps_panel.show()
        self.preparation_panel.show()
        self.pipeline_panel.show()
        self.print_overview_button.setVisible(self._active_print_detected)
        self.return_to_workflow.hide()

    def _browse_program(self, field: QLineEdit) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select executable")
        if path:
            field.setText(path)

    def _browse_file(self, field: QLineEdit, file_filter: str) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select file", filter=file_filter)
        if path:
            field.setText(path)

    def _choose_gcode(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Cura G-code", filter="G-code (*.gcode);;All files (*)"
        )
        if path:
            self.gcode_path = path
            self.gcode_display.setText(path)
            self.print_button.setEnabled(Path(path).is_file())
            self.settings.setValue("last_gcode", path)

    def _launch_cura(self) -> None:
        executable = self.cura_path.text().strip()
        if not executable or not Path(executable).exists() and not discover_tool((executable,)):
            self._show_error("Cura was not found. Set its executable path first.")
            return
        model = self.model_path.text()
        args = [model] if model and Path(model).is_file() else []
        started, _process_id = QProcess.startDetached(executable, args)
        if not started:
            self._show_error(f"Could not start Cura: {executable}")

    def _choose_model(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select a model",
            filter="3D models (*.stl *.obj *.3mf *.amf);;All files (*)",
        )
        if path:
            self.model_path.setText(path)
            self.settings.setValue("last_model", path)

    def _convert_and_print(self) -> None:
        if (
            self.converter_process.state() != QProcess.ProcessState.NotRunning
            or self.printer_process.state() != QProcess.ProcessState.NotRunning
        ):
            return
        if not self.gcode_path or not Path(self.gcode_path).is_file():
            self._show_error("Select an existing Cura G-code file first.")
            return
        if not self.port.currentText().strip():
            self._show_error("Select a printer port before sending the print.")
            return
        binary = self.minimover_path.text().strip()
        if not binary or not Path(binary).is_file():
            self._show_error("MiniMover executable not found. Set its path in Settings.")
            return
        script = Path(self.converter_path.text()).expanduser()
        if not script.is_file():
            self._show_error("Converter script not found. Set its path in Settings.")
            return

        try:
            self._pending_print_target_temperature = extract_gcode_target_temperature(
                self.gcode_path
            )
        except OSError as error:
            self._show_error(f"Could not read the selected G-code file: {error}")
            return

        self.three_w_path = str(Path(self.gcode_path).with_suffix(".3w"))
        self._print_after_conversion = True
        self.settings.setValue("last_gcode", self.gcode_path)
        self._set_busy(True, "Converting G-code…")
        self._converter_output_buffer = ""
        self.converter_process.start(
            sys.executable, [str(script), self.gcode_path, self.three_w_path]
        )

    def _converter_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        self._set_busy(False)
        self._read_converter_output()
        output = self._converter_output_buffer.strip()
        if exit_code != 0:
            self._print_after_conversion = False
            self._show_error(output or f"Converter exited with status {exit_code}.")
            return
        if not Path(self.three_w_path).is_file():
            self._print_after_conversion = False
            self._show_error(
                "Converter exited successfully but did not create the expected .3w file."
            )
            return
        if not verify_3w_file(self.three_w_path):
            self._print_after_conversion = False
            self._show_error("The generated .3w file failed its header or CRC validation.")
            return
        if self._print_after_conversion:
            self._print_after_conversion = False
            self._start_print()
        else:
            self._set_busy(False)
            self.state_label.setText("File converted")

    def _read_converter_output(self) -> None:
        output = bytes(self.converter_process.readAllStandardOutput()).decode(errors="replace")
        if output:
            self._converter_output_buffer += output
            self.log.setText(self._converter_output_buffer[-1200:])

    def _start_print(self) -> None:
        if self.printer_process.state() != QProcess.ProcessState.NotRunning:
            return
        binary = self.minimover_path.text().strip()
        port = self.port.currentText().strip()
        if not binary or not Path(binary).is_file():
            self._set_busy(False)
            self._show_error("MiniMover executable not found. Set its path in Settings.")
            return
        if not port:
            self._set_busy(False)
            self._show_error("Select a printer port before sending the print.")
            return
        if not self.three_w_path or not Path(self.three_w_path).is_file():
            self._set_busy(False)
            self._show_error("G-code conversion did not create the expected .3w file.")
            return

        stdbuf = discover_tool(("stdbuf",))
        program, args = build_minimover_print_command(binary, port, self.three_w_path, stdbuf)
        self.settings.setValue("serial_port", port)
        self._set_busy(True, "Connecting / transferring")
        self.progress.setValue(0)
        self.progress.setFormat("Waiting for printer status")
        for value, detail in (
            (self.temperature_value, self.temperature_detail),
            (self.elapsed_value, self.elapsed_detail),
            (self.remaining_value, self.remaining_detail),
            (self.finish_value, self.finish_detail),
        ):
            value.setText("—")
            detail.setText("Waiting for printer data")
        self.telemetry.setText("No telemetry received yet.")
        self.print_button.setEnabled(False)
        self._pending_print_port = port
        self.printer_process.start(program, args)

    def _printer_started(self) -> None:
        self._active_print_detected = True
        self._observation_dismissed = True
        self.settings.setValue("current_print_port", self._pending_print_port)
        if self._pending_print_target_temperature is None:
            self.settings.remove("current_print_target_temperature")
        else:
            self.settings.setValue(
                "current_print_target_temperature",
                self._pending_print_target_temperature,
            )
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            self._show_error("Could not save the current print's G-code temperature.")
        self._publish_widget_status()

    def _read_printer_output(self) -> None:
        self._printer_output_buffer += bytes(self.printer_process.readAllStandardOutput()).decode(
            errors="replace"
        )
        lines = self._printer_output_buffer.split("\n")
        self._printer_output_buffer = lines.pop()
        for line in lines:
            if line.strip():
                self.log.setText(line.strip()[-1200:])
            status = parse_minimover_status(line)
            if status is None:
                continue
            self._display_telemetry(status, use_cached_target=True)

    def _display_telemetry(
        self, status: PrintTelemetry, *, use_cached_target: bool = False
    ) -> None:
        self.state_label.setText(status.state)
        target_temperature = status.target_extruder_temperature
        cached_target_used = False
        if target_temperature is None and use_cached_target:
            target_temperature = self._cached_print_target_temperature(
                self.port.currentText().strip()
            )
            cached_target_used = target_temperature is not None
        if target_temperature is not None and target_temperature > 0:
            actual_temperature = (
                str(status.extruder_temperature) if status.extruder_temperature is not None else "—"
            )
            self.temperature_value.setText(f"{actual_temperature} / {target_temperature} °C")
            self.temperature_detail.setText(
                "Actual / cached G-code target" if cached_target_used else "Actual / target"
            )
        elif status.extruder_temperature is not None:
            self.temperature_value.setText(f"{status.extruder_temperature} °C")
            self.temperature_detail.setText("Current temperature")
        else:
            self.temperature_value.setText("—")
            self.temperature_detail.setText("Not reported")

        if status.elapsed_minutes is not None:
            self.elapsed_value.setText(_format_duration(status.elapsed_minutes))
            if status.remaining_minutes is not None:
                total_minutes = status.elapsed_minutes + status.remaining_minutes
                self.elapsed_detail.setText(
                    f"Printer-reported · {_format_duration(total_minutes)} total"
                )
            else:
                self.elapsed_detail.setText("Printer-reported")
        else:
            self.elapsed_value.setText("—")
            self.elapsed_detail.setText("Not reported")

        if status.remaining_minutes is not None:
            self.remaining_value.setText(_format_duration(status.remaining_minutes))
            self.remaining_detail.setText("Printer estimate")
            completion = datetime.now().astimezone() + timedelta(minutes=status.remaining_minutes)
            self.finish_value.setText(f"{completion:%H:%M}")
            self.finish_detail.setText("Estimated local time")
        else:
            self.remaining_value.setText("—")
            self.remaining_detail.setText("Not reported")
            self.finish_value.setText("—")
            self.finish_detail.setText("Unavailable")

        self.telemetry.setText(
            "Finish time is estimated from the printer-reported remaining time."
            if status.remaining_minutes is not None
            else "No printer time estimate available."
        )
        if status.progress_percent is not None:
            self.progress.setValue(status.progress_percent)
            self.progress.setFormat(f"{status.progress_percent}% — printer-reported")
        else:
            self.progress.setFormat("Progress not reported")
        self._publish_widget_status(status)

    def _publish_widget_status(self, status: PrintTelemetry | None = None) -> None:
        self._widget_status = {
            "active": self._active_print_detected,
            "updated_at": int(datetime.now().timestamp() * 1000),
            "state": self.state_label.text(),
            "temperature": self.temperature_value.text(),
            "progress_percent": status.progress_percent if status else None,
            "elapsed": (
                self.elapsed_value.text()
                if status is not None and status.elapsed_minutes is not None
                else None
            ),
            "remaining": (
                self.remaining_value.text()
                if status is not None and status.remaining_minutes is not None
                else None
            ),
            "finish_time": (
                self.finish_value.text()
                if status is not None and status.remaining_minutes is not None
                else None
            ),
        }

    def widget_status_json(self) -> str:
        return json.dumps(self._widget_status, separators=(",", ":"))

    def _cached_print_target_temperature(self, port: str) -> int | None:
        if self.settings.value("current_print_port", "") != port:
            return None
        try:
            temperature = int(self.settings.value("current_print_target_temperature"))
        except (TypeError, ValueError):
            return None
        return temperature if temperature > 0 else None

    def _clear_cached_print_target_temperature(self, port: str) -> None:
        if self.settings.value("current_print_port", "") != port:
            return
        self.settings.remove("current_print_port")
        self.settings.remove("current_print_target_temperature")
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            self._show_error("Could not clear the completed print's temperature cache.")

    def _printer_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        if self._closing:
            return
        self._set_busy(False)
        if exit_status == QProcess.ExitStatus.CrashExit:
            self.state_label.setText("MiniMover disconnected")
            self._show_error("MiniMover exited unexpectedly. Check the serial connection and logs.")
        elif exit_code == 0:
            self.state_label.setText("MiniMover disconnected")
            self.telemetry.setText(
                "MiniMover ended its session; printer completion is not inferred."
            )
        else:
            self.state_label.setText("Print session failed")
            self._show_error(f"MiniMover exited with status {exit_code}.")
        self._publish_widget_status()
        self._probe_printer_status()

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self.settings_button.setEnabled(not busy)
        self.launch_cura.setEnabled(not busy)
        self.choose_gcode_button.setEnabled(not busy)
        self.port.setEnabled(not busy)
        self.refresh_ports_button.setEnabled(not busy)
        self.print_button.setEnabled(not busy and Path(self.gcode_path).is_file())
        if message:
            self.state_label.setText(message)

    def _converter_process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._print_after_conversion = False
            self._set_busy(False)
            self._show_error(f"Could not start converter: {self.converter_process.errorString()}")

    def _printer_process_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._set_busy(False)
            self._active_print_detected = False
            self._publish_widget_status()
            self._show_error(f"Could not start MiniMover: {self.printer_process.errorString()}")

    def _show_error(self, message: str) -> None:
        QMessageBox.critical(self, "AnyPrint", message)

    def closeEvent(self, event) -> None:
        self._closing = True
        self.settings.setValue("cura", self.cura_path.text())
        self.settings.setValue("converter", self.converter_path.text())
        self.settings.setValue("minimover", self.minimover_path.text())
        self.settings.setValue("serial_port", self.port.currentText())
        self.settings.setValue("last_gcode", self.gcode_path)
        self.settings.setValue("last_model", self.model_path.text())
        self.status_poll_timer.stop()
        if self.status_process.state() != QProcess.ProcessState.NotRunning:
            self.status_process.kill()
            self.status_process.waitForFinished(1000)
        if self.printer_process.state() != QProcess.ProcessState.NotRunning:
            answer = QMessageBox.question(
                self,
                "Continue monitoring in the background?",
                "Closing AnyPrint will disconnect the current MiniMover session. A background "
                "monitor will reconnect and track the active print until the printer reports idle. "
                "Continue?",
                QMessageBox.StandardButton.Close | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Close:
                self._closing = False
                if self._active_print_detected:
                    self.status_poll_timer.start()
                event.ignore()
                return
            self.printer_process.terminate()
            if not self.printer_process.waitForFinished(2000):
                self.printer_process.kill()
                self.printer_process.waitForFinished(1000)
        if self.converter_process.state() != QProcess.ProcessState.NotRunning:
            self.converter_process.terminate()
            if not self.converter_process.waitForFinished(1000):
                self.converter_process.kill()
                self.converter_process.waitForFinished(1000)
        self._handoff_to_monitor = self._active_print_detected
        self._handoff_port = self.port.currentText().strip()
        self._handoff_minimover = self.minimover_path.text().strip()
        self._active_print_detected = False
        self._publish_widget_status()
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("AnyPrint")
    app.setOrganizationName("AnyPrint")
    monitor_error = stop_background_monitor()
    if monitor_error:
        QMessageBox.critical(None, "AnyPrint", monitor_error)
        return 1
    window = AnyPrintWindow()
    widget_service = PrintStatusService(window.widget_status_json, window)
    service_error = widget_service.start()
    if service_error:
        window.log.setText(f"Print status widget unavailable: {service_error}")
    window.show()
    try:
        exit_code = app.exec()
    finally:
        widget_service.stop()
    if window._handoff_to_monitor:
        if not window._handoff_port or not Path(window._handoff_minimover).is_file():
            QMessageBox.critical(
                None,
                "AnyPrint",
                "The background print monitor could not start because the printer port "
                "or MiniMover path is unavailable.",
            )
            return 1
        started, _process_id = QProcess.startDetached(
            sys.executable,
            [
                "-m",
                "anyprint.monitor",
                "--minimover",
                window._handoff_minimover,
                "--port",
                window._handoff_port,
            ],
        )
        if not started:
            QMessageBox.critical(None, "AnyPrint", "Could not start the background print monitor.")
            return 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
