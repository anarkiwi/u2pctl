"""The FTP server of a simulated device.

It offers the command set of the firmware's ``ftpd.cc`` and nothing more, so a client
that relies on REST, APPE, EPSV or MDTM fails here as it would on hardware.
"""

from __future__ import annotations

import datetime
import socket
import socketserver
from pathlib import Path

from .servers import _Server, abort
from .state import DeviceState

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
FEATURES = "211-Features:\r\n SIZE\r\n MLST size*;type*;modify*\r\n MLSD\r\n211 End"
OPEN_COMMANDS = ("USER", "PASS", "QUIT")
BLOCK = 8192


class FtpSession(socketserver.StreamRequestHandler):
    state: DeviceState

    def setup(self) -> None:
        super().setup()
        self.cwd = "/"
        self.authenticated = False
        self.passive: socket.socket | None = None
        self.active: tuple[str, int] | None = None
        self.rename_from: Path | None = None

    def reply(self, text: str) -> None:
        self.wfile.write(text.encode("utf-8") + b"\r\n")

    def handle(self) -> None:
        state = self.state
        if (
            not state.powered
            or state.current["Network Settings"].get("FTP File Service") == "Disabled"
        ):
            abort(self.connection)
            return
        host = self.connection.getsockname()[0]
        peer = self.client_address
        self.reply(f"220 {state.product} FTP: IP = {host}. Hello {peer[0]}:{peer[1]}")
        try:
            while line := self.rfile.readline(1024):
                verb, _, argument = (
                    line.decode("utf-8", errors="replace").rstrip("\r\n").partition(" ")
                )
                verb = verb.upper()
                if not state.powered:
                    abort(self.connection)
                    return
                if not self.authenticated and verb not in OPEN_COMMANDS:
                    self.reply("530 Not logged in.")
                    continue
                handler = getattr(self, f"cmd_{verb}", None)
                if handler is None:
                    self.reply("502 Command not implemented.")
                    continue
                if handler(argument) is False:
                    return
        except OSError:
            pass
        finally:
            self._drop_data()

    def _drop_data(self) -> None:
        if self.passive is not None:
            self.passive.close()
        self.passive = self.active = None

    def _path(self, argument: str) -> Path | None:
        return self.state.resolve(argument or ".", self.cwd)

    def _device_path(self, target: Path) -> str:
        relative = target.resolve().relative_to(self.state.root.resolve()).as_posix()
        return "/" if relative == "." else "/" + relative

    def _writable(self, target: Path | None) -> bool:
        """The device root only holds the storage devices; nothing can be created in it."""
        return target is not None and target.parent != self.state.root and target != self.state.root

    def _data(self) -> socket.socket | None:
        try:
            if self.passive is not None:
                self.passive.settimeout(10)
                connection, _ = self.passive.accept()
                return connection
            if self.active is not None:
                return socket.create_connection(self.active, timeout=10)
        except OSError:
            return None
        finally:
            if self.passive is not None:
                self.passive.close()
                self.passive = None
        return None

    def cmd_USER(self, argument: str) -> None:
        self.reply("331 User name okay, need password.")

    def cmd_PASS(self, argument: str) -> None:
        password = self.state.password
        if not password or argument == password:
            self.authenticated = True
            self.reply("230 User logged in, proceed.")
        else:
            self.reply("530 Not logged in.")

    def cmd_QUIT(self, argument: str) -> bool:
        self.reply("221 Goodbye.")
        return False

    def cmd_NOOP(self, argument: str) -> None:
        self.reply("200 Command okay.")

    cmd_TYPE = cmd_NOOP

    def cmd_MODE(self, argument: str) -> None:
        self.reply("502 Command not implemented.")

    def cmd_SYST(self, argument: str) -> None:
        self.reply("214 UNIX system type.")

    def cmd_FEAT(self, argument: str) -> None:
        self.reply(FEATURES)

    def cmd_PWD(self, argument: str) -> None:
        self.reply(f'257 "{self.cwd}" is current directory.')

    cmd_XPWD = cmd_PWD

    def cmd_CWD(self, argument: str) -> None:
        target = self._path(argument)
        if target is not None and target.is_dir():
            self.cwd = self._device_path(target)
            self.reply("250 Requested file action okay, completed.")
        else:
            self.reply("550 Requested action not taken.")

    def cmd_CDUP(self, argument: str) -> None:
        self.cmd_CWD("..")

    def cmd_PASV(self, argument: str) -> None:
        self._drop_data()
        host = self.connection.getsockname()[0]
        self.passive = socket.create_server((host, 0))
        port = self.passive.getsockname()[1]
        numbers = ",".join(host.split("."))
        self.reply(f"227 Entering Passive Mode ({numbers},{port >> 8},{port & 0xFF}).")

    def cmd_PORT(self, argument: str) -> None:
        fields = argument.split(",")
        if len(fields) != 6 or not all(f.isdigit() for f in fields):
            self.reply("501 Syntax error in parameters or arguments.")
            return
        self._drop_data()
        self.active = (".".join(fields[:4]), int(fields[4]) << 8 | int(fields[5]))
        self.reply("200 Command okay.")

    def cmd_ABOR(self, argument: str) -> None:
        self._drop_data()

    def _facts(self, entry: Path) -> tuple[str, int, datetime.datetime]:
        stat = entry.stat()
        kind = "dir" if entry.is_dir() else "file"
        return (
            kind,
            (0 if entry.is_dir() else stat.st_size),
            datetime.datetime.fromtimestamp(stat.st_mtime),
        )

    def _listing(self, argument: str, style: int) -> None:
        while argument.startswith("-"):
            argument = argument.partition(" ")[2]
        target = self._path(argument)
        if target is None or not target.is_dir():
            self.reply("451 Requested action aborted: local error in processing.")
            return
        connection = self._data()
        if connection is None:
            self.reply("425 Can't open data connection, use PORT or PASV first.")
            return
        self.reply("150 File status okay; about to open data connection.")
        lines = []
        for entry in sorted(target.iterdir()):
            kind, size, when = self._facts(entry)
            if style == 1:
                lines.append(entry.name)
            elif style == 2:
                lines.append(f"type={kind};size={size};modify={when:%Y%m%d%H%M%S}; {entry.name}")
            else:
                flag = "d" if kind == "dir" else "-"
                stamp = f"{MONTHS[when.month - 1]} {when.day:02d} {when:%H:%M}"
                lines.append(f"{flag}rw-rw-rw-   1 user     ftp  {size:11d} {stamp} {entry.name}")
        with connection:
            connection.sendall("".join(line + "\r\n" for line in lines).encode("utf-8"))
        self.reply("226 Closing data connection.")

    def cmd_LIST(self, argument: str) -> None:
        self._listing(argument, 0)

    def cmd_NLST(self, argument: str) -> None:
        self._listing(argument, 1)

    def cmd_MLSD(self, argument: str) -> None:
        self._listing(argument, 2)

    def cmd_MLST(self, argument: str) -> None:
        target = self._path(argument)
        if target is None or not target.exists():
            self.reply("550 Requested action not taken.")
            return
        kind, size, when = self._facts(target)
        facts = f"type={kind};" + (f"size={size};" if kind == "file" else "")
        line = f"{facts}modify={when:%Y%m%d%H%M%S}; {target.name}"
        self.reply(f"250- Listing {target.name}\r\n{line}\r\n250 End")

    def cmd_SIZE(self, argument: str) -> None:
        target = self._path(argument) if argument else None
        if not argument:
            self.reply("501 Syntax error in parameters or arguments.")
        elif target is None or not target.exists():
            self.reply("550 Requested action not taken.")
        else:
            self.reply(f"213 {self._facts(target)[1]}")

    def cmd_RETR(self, argument: str) -> bool | None:
        target = self._path(argument)
        if target is None or not target.is_file():
            self.reply("550 Requested action not taken.")
            return None
        connection = self._data()
        if connection is None:
            self.reply("425 Can't open data connection, use PORT or PASV first.")
            return None
        data = target.read_bytes()
        self.reply(f"150 Opening BINARY mode data connection for {argument} ({len(data)} bytes).")
        operation = f"RETR {self._device_path(target)}"
        if self.state.take_fault("ftp_interrupt", operation):
            connection.sendall(data[: len(data) // 2])
            abort(connection)
            abort(self.connection)
            return False
        if self.state.take_fault("ftp_fail_transfer", operation):
            connection.sendall(data[: len(data) // 2])
            connection.close()
            self.reply("426 Connection closed; transfer aborted.")
            return None
        if self.state.take_fault("ftp_corrupt_read", operation) and data:
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        with connection:
            connection.sendall(data)
        self.reply("226 Closing data connection.")
        return None

    def cmd_STOR(self, argument: str) -> bool | None:
        target = self._path(argument)
        connection = self._data()
        if connection is None:
            self.reply("425 Can't open data connection, use PORT or PASV first.")
            return None
        self.reply(f"150 Opening BINARY mode data connection for {argument}.")
        chunks = []
        with connection:
            while block := connection.recv(BLOCK):
                chunks.append(block)
        data = b"".join(chunks)
        state = self.state
        operation = f"STOR {argument}"
        if state.take_fault("ftp_interrupt", operation):
            abort(self.connection)
            return False
        if state.take_fault("ftp_fail_transfer", operation):
            self.reply("426 Connection closed; transfer aborted.")
            return None
        with state.lock:
            full = (
                state.storage_limit is not None
                and state.used_bytes() + len(data) > state.storage_limit
            )
            if (
                full
                or not self._writable(target)
                or state.take_fault("ftp_storage_full", operation)
            ):
                self.reply("452 Requested action not taken.")
                return None
            assert target is not None
            if state.take_fault("ftp_corrupt_store", operation) and data:
                data = bytes([data[0] ^ 0xFF]) + data[1:]
            try:
                target.write_bytes(data)
            except OSError:
                self.reply("452 Requested action not taken.")
                return None
        self.reply("226 Closing data connection.")
        return None

    def cmd_MKD(self, argument: str) -> None:
        target = self._path(argument) if argument else None
        if not argument:
            self.reply("501 Syntax error in parameters or arguments.")
        elif (
            not self._writable(target)
            or target is None
            or target.exists()
            or not target.parent.is_dir()
        ):
            self.reply("553 Requested action not taken.")
        else:
            target.mkdir()
            self.reply(f'257 "{self._device_path(target)}" created.')

    cmd_XMKD = cmd_MKD

    def _removable(self, target: Path | None, directory: bool) -> bool:
        if target is None or not self._writable(target) or not target.exists():
            return False
        if directory:
            return target.is_dir() and not any(target.iterdir())
        return target.is_file()

    def _delete(self, argument: str, directory: bool) -> None:
        target = self._path(argument) if argument else None
        if not argument:
            self.reply("501 Syntax error in parameters or arguments.")
        elif target is None or not self._removable(target, directory):
            self.reply("550 Requested action not taken.")
        elif directory:
            target.rmdir()
            self.reply("250 Requested file action okay, completed.")
        else:
            target.unlink()
            self.reply("250 Requested file action okay, completed.")

    def cmd_RMD(self, argument: str) -> None:
        self._delete(argument, True)

    cmd_XRMD = cmd_RMD

    def cmd_DELE(self, argument: str) -> None:
        self._delete(argument, False)

    def cmd_RNFR(self, argument: str) -> None:
        target = self._path(argument) if argument else None
        if target is None or not target.exists():
            self.reply("501 Syntax error in parameters or arguments.")
            return
        self.rename_from = target
        self.reply("350 Requested file action pending further information.")

    def cmd_RNTO(self, argument: str) -> None:
        source, self.rename_from = self.rename_from, None
        target = self._path(argument) if argument else None
        if source is None:
            self.reply("503 Bad sequence of commands.")
        elif target is None or not self._writable(target) or target.exists():
            self.reply("450 Requested file action not taken.")
        else:
            source.rename(target)
            self.reply("250 Requested file action okay, completed.")


class FtpServer(_Server):
    def __init__(self, state: DeviceState, host: str, port: int) -> None:
        handler = type("Session", (FtpSession,), {"state": state})

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

            def handle_error(self, request: object, client_address: object) -> None:
                pass

        self.server = Server((host, port), handler)
