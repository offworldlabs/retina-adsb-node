"""readsb: build its command line and keep one process running."""

from __future__ import annotations

import logging
import subprocess
import time
from pathlib import Path

from .settings import Settings

log = logging.getLogger("retina-adsb-node")


READSB_RESTART_DELAY_S = 5.0


def readsb_command(
    settings: Settings, binary: str, json_dir: Path, beast_port: int | None, bind: str, device: str | None = None
) -> list[str]:
    """beast_port None: no Beast output (the port belongs to another program on the node)."""
    command = [binary, "--net", "--quiet", f"--write-json={json_dir}", "--write-json-every=1"]
    if beast_port is not None:
        command += [f"--net-bind-address={bind}", f"--net-bo-port={beast_port}"]
    command.append("--net-connector-delay=5")
    if settings.location:
        lat, lon = settings.location
        command += [f"--lat={lat}", f"--lon={lon}"]
    command += [f"--net-connector={r.connector()}" for r in settings.receivers]
    # Always explicit: readsb built with RTL-SDR support would otherwise open
    # whatever RTL device it finds, including one we chose not to claim.
    command += ["--device-type=rtlsdr", f"--device={device}"] if device is not None else ["--device-type=none"]
    return command


def loggable(command: list[str]) -> str:
    """The readsb command for the log, with the node's location left out."""
    return " ".join(
        "--lat=..." if a.startswith("--lat=") else "--lon=..." if a.startswith("--lon=") else a for a in command
    )


class Readsb:
    """Keeps one readsb process running, restarting it if it exits. No command: nothing runs."""

    def __init__(self, command: list[str] | None):
        self.command = command
        self.process: subprocess.Popen | None = None
        self.restarts = 0
        self._next_start = 0.0

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def set_command(self, command: list[str] | None) -> None:
        """Switch to a new command (the dongle was claimed or released). Not counted as a restart."""
        if command == self.command:
            return
        self.stop()
        self.command, self.process, self._next_start = command, None, 0.0

    def supervise(self) -> None:
        if self.command is None or self.running():
            return
        if self.process is not None:
            log.warning("readsb exited with %s", self.process.returncode)
            self.process = None
            self.restarts += 1
            self._next_start = time.monotonic() + READSB_RESTART_DELAY_S
        if time.monotonic() >= self._next_start:
            log.info("starting readsb: %s", loggable(self.command))
            try:
                self.process = subprocess.Popen(self.command)
            except OSError as exc:
                log.error("cannot start readsb: %s", exc)
                self._next_start = time.monotonic() + READSB_RESTART_DELAY_S

    def stop(self) -> None:
        if self.running():
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
