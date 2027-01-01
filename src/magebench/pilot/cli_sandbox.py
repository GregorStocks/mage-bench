"""Isolate host CLIs from user settings, files, plugins and unrelated credentials."""

import json
import socket
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

HOME = "/home/seat"
ENV = {"HOME": HOME, "USER": "seat", "PATH": "/usr/bin:/bin"}


def sandbox(cli: str, executable: str) -> list[str]:
    args = [
        "bwrap",
        "--die-with-parent",
        "--unshare-all",
        "--share-net",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--symlink",
        "usr/bin",
        "/bin",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",  # noqa: S108 - empty tmpfs inside a private mount namespace
        "--tmpfs",
        "/home",
        "--dir",
        HOME + "/game",
        "--chdir",
        HOME + "/game",
        "--ro-bind",
        cli,
        executable,
    ]
    for path in ("/etc/ssl/certs/ca-certificates.crt", "/etc/resolv.conf", "/etc/hosts"):
        args.extend(["--ro-bind", path, path])
    return args


@dataclass
class Game:
    tools: list[str]
    capture: Callable[[str], int]
    links: socket.socket
    directory: Path

    def link(self, link: list) -> None:
        self.links.sendto(json.dumps(link).encode(), str(self.directory / "game.sock"))

    @property
    def finished(self) -> bool:
        return (self.directory / "finished").is_file()
