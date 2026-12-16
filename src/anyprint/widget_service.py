"""D-Bus bridge for the KDE Plasma print-status widget."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Slot
from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage


class PrintStatusService(QObject):
    SERVICE_NAME = "org.anyprint.AnyPrint"
    OBJECT_PATH = "/org/anyprint/PrintStatus"
    INTERFACE_NAME = "local.PrintStatusService"

    def __init__(
        self,
        status_provider: Callable[[], str],
        parent: QObject | None = None,
        *,
        stop_callback: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._status_provider = status_provider
        self._stop_callback = stop_callback
        self._connection = QDBusConnection.sessionBus()
        self._service_registered = False
        self._object_registered = False

    def start(self) -> str | None:
        if not self._connection.isConnected():
            return self._connection.lastError().message() or "Session D-Bus is unavailable."
        if not self._connection.registerService(self.SERVICE_NAME):
            return self._connection.lastError().message()
        self._service_registered = True

        registered = self._connection.registerObject(
            self.OBJECT_PATH,
            self,
            QDBusConnection.RegisterOption.ExportAllSlots,
        )
        if not registered:
            error = self._connection.lastError().message()
            self._connection.unregisterService(self.SERVICE_NAME)
            self._service_registered = False
            return error
        self._object_registered = True
        return None

    def stop(self) -> None:
        if self._object_registered:
            self._connection.unregisterObject(self.OBJECT_PATH)
            self._object_registered = False
        if self._service_registered:
            self._connection.unregisterService(self.SERVICE_NAME)
            self._service_registered = False

    @Slot(result=str)
    def GetStatus(self) -> str:
        return self._status_provider()

    @Slot(result=bool)
    def Stop(self) -> bool:
        return self._stop_callback() if self._stop_callback else False


def stop_background_monitor() -> str | None:
    connection = QDBusConnection.sessionBus()
    if not connection.isConnected():
        return None

    interface = QDBusInterface(
        PrintStatusService.SERVICE_NAME,
        PrintStatusService.OBJECT_PATH,
        PrintStatusService.INTERFACE_NAME,
        connection,
    )
    reply = interface.call("Stop")
    if reply.type() == QDBusMessage.MessageType.ErrorMessage:
        if reply.errorName() == "org.freedesktop.DBus.Error.ServiceUnknown":
            return None
        return reply.errorMessage()
    if not reply.arguments() or not reply.arguments()[0]:
        return "Another AnyPrint process is using the printer and could not release it."
    return None
