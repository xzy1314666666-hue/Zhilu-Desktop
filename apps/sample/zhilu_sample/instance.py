"""同一用户只运行一份指路；本机再次启动只发送显示请求。"""
import hashlib
from pathlib import Path

from PyQt6.QtCore import QObject, QLockFile, QStandardPaths, QTimer, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket


class InstanceError(RuntimeError):
    pass


class AppInstance(QObject):
    requested = pyqtSignal()

    def __init__(self, parent=None, *, directory=None):
        super().__init__(parent)
        self.directory = Path(directory) if directory is not None else Path(
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
        identity = str(self.directory.resolve()).casefold().encode('utf-8')
        self.name = 'zhilu-' + hashlib.sha256(identity).hexdigest()[:24]
        self._lock = None
        self._server = None

    def claim(self):
        """返回 False 表示已通知原实例；无法通知时报告错误，不启动第二套钩子。"""
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise InstanceError('无法创建指路的本机运行目录，请检查磁盘权限。') from exc
        self._lock = QLockFile(str(self.directory / 'instance.lock'))
        # 不按存续时长清锁；Qt 仍会按 PID 识别已崩溃的原进程。
        self._lock.setStaleLockTime(0)
        if not self._lock.tryLock(0):
            socket = QLocalSocket(self)
            socket.connectToServer(self.name)
            if not socket.waitForConnected(800):
                socket.abort()
                raise InstanceError('指路可能正在启动或退出，请稍后再次打开。')
            written = socket.write(b'show\n')
            sent = written == 5 and (socket.bytesToWrite() == 0 or socket.waitForBytesWritten(800))
            socket.disconnectFromServer()
            if not sent:
                raise InstanceError('未能唤回已运行的指路，请稍后重试。')
            return False

        # 持有锁之后才能移除旧管道，不能误断开正在工作的原实例。
        QLocalServer.removeServer(self.name)
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._accept)
        if not self._server.listen(self.name):
            self.close()
            raise InstanceError('无法建立指路的本机唤起入口，请稍后重试。')
        return True

    def _accept(self):
        while self._server and self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            socket.setReadBufferSize(32)
            socket.disconnected.connect(socket.deleteLater)
            timeout = QTimer(socket)
            timeout.setSingleShot(True)
            timeout.timeout.connect(socket.abort)
            timeout.start(1000)
            self._read(socket)
            socket.readyRead.connect(lambda socket=socket: self._read(socket))

    def _read(self, socket):
        if not socket.canReadLine():
            return
        message = bytes(socket.readLine(32))
        if message == b'show\n':
            self.requested.emit()
        socket.disconnectFromServer()

    def close(self):
        if self._server is not None:
            self._server.close()
        if self._lock is not None:
            self._lock.unlock()
