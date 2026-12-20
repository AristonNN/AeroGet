"""One writer per profile. No settings/API/queue access before the lock."""

from hashlib import sha256

from PySide6.QtCore import QLockFile
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QMessageBox


class ProfileLock:
    def __init__(self, folder):
        self.folder = folder.resolve()
        self.lock = QLockFile(str(self.folder / "desktop.lock"))
        # Long downloads must never make a live process look stale.
        self.lock.setStaleLockTime(0)
        self.name = "AeroGet-" + sha256(str(self.folder).casefold().encode()).hexdigest()[:24]
        self.server = QLocalServer()
        self.server.setSocketOptions(QLocalServer.UserAccessOption)

    def acquire(self):
        try:
            self.folder.mkdir(exist_ok=True, parents=True)
        except OSError:
            QMessageBox.warning(None, "AeroGet", "无法创建配置目录。为保护队列，本次未启动。")
            return False
        if self.lock.tryLock(0):
            return True
        if self.lock.error() == QLockFile.LockFailedError:
            peer = QLocalSocket()
            peer.connectToServer(self.name)
            peer.waitForConnected(750)
            peer.disconnectFromServer()
        else:
            QMessageBox.warning(None, "AeroGet", "无法锁定配置目录。为保护队列，本次未启动。")
        return False

    def attach(self, window):
        def activate():
            while self.server.hasPendingConnections():
                client = self.server.nextPendingConnection()
                client.close()
                client.deleteLater()
            if window.isMinimized():
                window.showNormal()
            window.raise_()
            window.activateWindow()

        self.server.newConnection.connect(activate)
        self.server.listen(self.name)

    def release(self):
        self.server.close()
        self.lock.unlock()
