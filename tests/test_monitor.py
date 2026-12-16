from PySide6.QtCore import QCoreApplication, QEventLoop, QSettings, QTimer

from anyprint import monitor as monitor_module
from anyprint.integrations import MiniMoverPrinterSnapshot, PrintTelemetry
from anyprint.monitor import BackgroundPrintMonitor, _status_from_snapshot


def test_status_payload_uses_cached_temperature_and_formats_estimates() -> None:
    snapshot = MiniMoverPrinterSnapshot(
        PrintTelemetry(
            state="Printing",
            extruder_temperature=201,
            progress_percent=42,
            elapsed_minutes=18,
            remaining_minutes=25,
        ),
        state_code=9502,
        substate_code=0,
        job_active=True,
    )

    status = _status_from_snapshot(snapshot, cached_target_temperature=205)

    assert status["active"]
    assert status["temperature"] == "201 / 205 °C"
    assert status["progress_percent"] == 42
    assert status["elapsed"] == "18 min"
    assert status["remaining"] == "25 min"
    assert status["finish_time"]


def test_background_monitor_stops_after_idle_status(tmp_path, monkeypatch) -> None:
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(
        QSettings.Format.IniFormat,
        QSettings.Scope.UserScope,
        str(tmp_path / "settings"),
    )
    calls_file = tmp_path / "calls"
    minimover = tmp_path / "minimover"
    minimover.write_text(
        "#!/usr/bin/env python3\n"
        "from pathlib import Path\n"
        f"calls_file = Path({str(calls_file)!r})\n"
        "calls = int(calls_file.read_text()) if calls_file.exists() else 0\n"
        "calls_file.write_text(str(calls + 1))\n"
        "if calls == 0:\n"
        "    print('Status: (9502, 0) Printing')\n"
        "    print('Printer status: 25% 1m 2m')\n"
        "    print('Extruder temp: 200 C, target temp: 210 C')\n"
        "else:\n"
        "    print('Status: (9511, 0) No job running')\n"
    )
    minimover.chmod(0o755)
    app = QCoreApplication.instance() or QCoreApplication([])

    class FakeStatusService:
        def __init__(self, _provider, _parent, *, stop_callback):
            self.stop_callback = stop_callback
            self.stopped = False

        def start(self):
            return None

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(monitor_module, "PrintStatusService", FakeStatusService)
    monitor = BackgroundPrintMonitor(str(minimover), "/dev/fake-printer", app)
    monitor.poll_timer.setInterval(10)
    monitor.idle_shutdown_timer.setInterval(10)
    loop = QEventLoop()
    monitor.idle_shutdown_timer.timeout.connect(loop.quit)
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.setInterval(2000)
    timeout.timeout.connect(loop.quit)

    assert monitor.start() is None
    timeout.start()
    loop.exec()
    timeout.stop()

    assert calls_file.read_text() == "2"
    assert monitor._status["active"] is False
    assert monitor.service.stopped
