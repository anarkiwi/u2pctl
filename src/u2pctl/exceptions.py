"""Exception hierarchy and the process exit codes each failure maps to."""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """Stable process exit codes of the ``u2pctl`` command."""

    OK = 0
    ERROR = 1
    USAGE = 2
    PARTIAL_FAILURE = 3
    UNREACHABLE = 4
    AUTH = 5
    UNSUPPORTED = 6
    DEVICE_ERROR = 7
    VERIFY_FAILED = 8
    INCOMPATIBLE = 9
    DIFFERENCES = 10


class UltimateError(Exception):
    """Base class of every error this package raises."""

    exit_code: ExitCode = ExitCode.ERROR


class ConfigurationError(UltimateError):
    """The local u2pctl configuration or a command argument is invalid."""

    exit_code = ExitCode.USAGE


class DeviceUnreachableError(UltimateError):
    """The device did not accept a connection."""

    exit_code = ExitCode.UNREACHABLE


class DeviceTimeoutError(DeviceUnreachableError):
    """The device accepted a connection but did not answer in time."""


class AuthenticationError(UltimateError):
    """The device rejected the network password, or one is required."""

    exit_code = ExitCode.AUTH


class UnsupportedOperationError(UltimateError):
    """The device model or firmware does not provide the operation."""

    exit_code = ExitCode.UNSUPPORTED


class ProtocolError(UltimateError):
    """The device answered with something the protocol does not allow."""

    exit_code = ExitCode.DEVICE_ERROR


class ApiError(UltimateError):
    """The device reported application errors, in an HTTP error or a 200 response."""

    exit_code = ExitCode.DEVICE_ERROR

    def __init__(self, status: int, errors: list[str], operation: str = "") -> None:
        self.status = status
        self.errors = errors
        self.operation = operation
        detail = "; ".join(errors) if errors else f"HTTP {status}"
        super().__init__(f"{operation}: {detail}" if operation else detail)


class TransferError(UltimateError):
    """An FTP transfer failed or was refused."""

    exit_code = ExitCode.DEVICE_ERROR


class VerificationError(UltimateError):
    """Data read back from the device does not match what was sent."""

    exit_code = ExitCode.VERIFY_FAILED


class IncompatibleFirmwareError(UltimateError):
    """A firmware image is not, or cannot be shown to be, for the device."""

    exit_code = ExitCode.INCOMPATIBLE


class FirmwareError(UltimateError):
    """A firmware archive, release index or upgrade state is unusable."""
