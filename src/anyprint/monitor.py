"""Background print monitor used after the AnyPrint window closes."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QProcess, QSettings, QTimer

from anyprint.integrations import MiniMoverPrinterSnapshot, parse_minimover_query_status
from anyprint.widget_service import PrintStatusService

POLL_INTERVAL_MS = 5000
PROCESS_TIMEOUT_MS = 10000
IDLE_SHUTDOWN_DELAY_MS = 5000
LOGGER = logging.getLogger("anyprint.monitor")


def _format_duration(minutes: int) -> str:
    hours, remaining_minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {remaining_minutes:02d} min"
    return f"{remaining_minutes} min"


def _configure_logging() -> None:
    state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    log_path = state_home / "anyprint" / "monitor.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            log_path,
            maxBytes=1_000_000,
            backupCount=2,
            encoding="utf-8",
        )
    except OSError as error:
        logging.basicConfig(level=logging.INFO)
        LOGGER.error("Could not open monitor log %s: %s", log_path, error)
        return

    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOGGER.setLevel(logging.INFO)
    LOGGER.addHandler(handler)


class BackgroundPrintMonitor:
    def __init__(self, minimover: str, port: str, application: QCoreApplication) -> None:
        self.minimover = minimover
        self.port = port
        self.application = application
        self.settings = QSettings("AnyPrint", "AnyPrint")
        self._status: dict[str, object] = {
            "active": False,
            "updated_at": int(datetime.now().timestamp() * 1000),
            "state": "Connecting to printer",
            "temperature": "—",
            "progress_percent": None,
            "elapsed": None,
            "remaining": None,
            "finish_time": None,
        }
        self._output = ""
        self._timed_out = False
        self._stopping = False
        self._idle = False
        self.process = QProcess(application)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.setStandardInputFile("/dev/null")
        self.process.readyReadStandardOutput.connect(self._read_output)
        self.process.finished.connect(self._process_finished)
        self.process.errorOccurred.connect(self._process_error)
        self.poll_timer = QTimer(application)
        self.poll_timer.setInterval(POLL_INTERVAL_MS)
        self.poll_timer.timeout.connect(self._probe)
        self.timeout_timer = QTimer(application)
        self.timeout_timer.setSingleShot(True)
        self.timeout_timer.setInterval(PROCESS_TIMEOUT_MS)
        self.timeout_timer.timeout.connect(self._handle_timeout)
        self.idle_shutdown_timer = QTimer(application)
        self.idle_shutdown_timer.setSingleShot(True)
        self.idle_shutdown_timer.setInterval(IDLE_SHUTDOWN_DELAY_MS)
        self.idle_shutdown_timer.timeout.connect(self.stop)
        self.service = PrintStatusService(
            self.status_json,
            application,
            stop_callback=self.stop,
        )

    def start(self) -> str | None:
        error = self.service.start()
        if error:
            return error
        LOGGER.info("Monitoring %s with MiniMover at %s", self.port, self.minimover)
        QTimer.singleShot(0, self._probe)
        return None

    def status_json(self) -> str:
        return json.dumps(self._status, separators=(",", ":"))

    def stop(self) -> bool:
        if self._stopping:
            return True
        self._stopping = True
        self.poll_timer.stop()
        self.timeout_timer.stop()
        self.idle_shutdown_timer.stop()
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.terminate()
            if not self.process.waitForFinished(2000):
                self.process.kill()
                if not self.process.waitForFinished(1000):
                    LOGGER.error("Could not stop the MiniMover status process.")
                    self._stopping = False
                    return False
        self.service.stop()
        LOGGER.info("Stopped background print monitoring.")
        QTimer.singleShot(0, self.application.quit)
        return True

    def _probe(self) -> None:
        if self._stopping or self._idle:
            return
        if self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self._output = ""
        self._timed_out = False
        self.process.start(self.minimover, ["-d", self.port, "-s"])
        self.timeout_timer.start()

    def _read_output(self) -> None:
        self._output += self.process.readAllStandardOutput().data().decode(errors="replace")

    def _handle_timeout(self) -> None:
        if self.process.state() == QProcess.ProcessState.NotRunning:
            return
        self._timed_out = True
        self.process.kill()

    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error != QProcess.ProcessError.FailedToStart:
            return
        self.timeout_timer.stop()
        LOGGER.error("Could not start MiniMover: %s", self.process.errorString())
        self._schedule_probe()

    def _process_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        self.timeout_timer.stop()
        self._read_output()
        if self._stopping:
            return
        if self._timed_out:
            LOGGER.warning("MiniMover status check timed out for %s.", self.port)
            self._schedule_probe()
            return

        snapshot = parse_minimover_query_status(self._output)
        if exit_code != 0 or snapshot is None:
            output = self._output.strip()
            LOGGER.warning(
                "MiniMover status check failed (exit %s): %s",
                exit_code,
                output or "no status response",
            )
            self._schedule_probe()
            return

        self._status = _status_from_snapshot(
            snapshot,
            self._cached_target_temperature(),
        )
        if snapshot.job_active:
            self._idle = False
            self.idle_shutdown_timer.stop()
            self.poll_timer.start()
            LOGGER.info("Printer reports an active job: %s", snapshot.telemetry.state)
            return

        self._idle = True
        self.poll_timer.stop()
        self._clear_cached_target_temperature()
        LOGGER.info("Printer reports idle; stopping monitor.")
        self.idle_shutdown_timer.start()

    def _schedule_probe(self) -> None:
        if not self._stopping and not self._idle:
            self.poll_timer.start()

    def _cached_target_temperature(self) -> int | None:
        if self.settings.value("current_print_port", "") != self.port:
            return None
        try:
            temperature = int(self.settings.value("current_print_target_temperature"))
        except (TypeError, ValueError):
            return None
        return temperature if temperature > 0 else None

    def _clear_cached_target_temperature(self) -> None:
        if self.settings.value("current_print_port", "") != self.port:
            return
        self.settings.remove("current_print_port")
        self.settings.remove("current_print_target_temperature")
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            LOGGER.error("Could not clear the completed print's temperature cache.")


def _status_from_snapshot(
    snapshot: MiniMoverPrinterSnapshot,
    cached_target_temperature: int | None,
) -> dict[str, object]:
    telemetry = snapshot.telemetry
    target_temperature = telemetry.target_extruder_temperature
    if target_temperature is None or target_temperature <= 0:
        target_temperature = cached_target_temperature

    if target_temperature is not None and target_temperature > 0:
        actual = (
            str(telemetry.extruder_temperature)
            if telemetry.extruder_temperature is not None
            else "—"
        )
        temperature = f"{actual} / {target_temperature} °C"
    elif telemetry.extruder_temperature is not None:
        temperature = f"{telemetry.extruder_temperature} °C"
    else:
        temperature = "—"

    finish_time = None
    if telemetry.remaining_minutes is not None:
        finish_time = (
            datetime.now().astimezone() + timedelta(minutes=telemetry.remaining_minutes)
        ).strftime("%H:%M")

    return {
        "active": snapshot.job_active,
        "updated_at": int(datetime.now().timestamp() * 1000),
        "state": telemetry.state,
        "temperature": temperature,
        "progress_percent": telemetry.progress_percent,
        "elapsed": (
            _format_duration(telemetry.elapsed_minutes)
            if telemetry.elapsed_minutes is not None
            else None
        ),
        "remaining": (
            _format_duration(telemetry.remaining_minutes)
            if telemetry.remaining_minutes is not None
            else None
        ),
        "finish_time": finish_time,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Monitor a print after AnyPrint closes.")
    parser.add_argument("--minimover", required=True)
    parser.add_argument("--port", required=True)
    args = parser.parse_args(argv)
    if not Path(args.minimover).is_file():
        parser.error(f"MiniMover executable not found: {args.minimover}")
    if not args.port.strip():
        parser.error("printer port cannot be empty")

    _configure_logging()
    application = QCoreApplication(sys.argv[:1])
    application.setOrganizationName("AnyPrint")
    application.setApplicationName("AnyPrint Monitor")
    monitor = BackgroundPrintMonitor(args.minimover, args.port, application)
    error = monitor.start()
    if error:
        LOGGER.error("Could not register the print status service: %s", error)
        return 1
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
