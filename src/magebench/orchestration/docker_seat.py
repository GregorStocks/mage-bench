"""Disposable Docker process, relay and terminal log owned by one managed game seat."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import IO

from magebench.orchestration.config import ExternalPlayer
from magebench.orchestration.game_service import Seat
from magebench.orchestration.seat_relay import SeatRelay

_ENTRYPOINT = Path(__file__).with_name("seat_entrypoint.py")
_MAX_OUTPUT = 32 * 1024 * 1024


def _create_args(player: ExternalPlayer) -> list[str]:
    # Everything after the image is argv inside the container. There are no
    # host paths, credentials, user-supplied Docker options or port mappings.
    args = [
        "create",
        "--interactive",
        "--init",
        "--label=magebench.seat",
        "--network=none",
        "--ipc=private",
        "--no-healthcheck",
        "--log-driver=none",
        "--user=65532:65532",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--pids-limit=128",
        "--cpus=1",
        "--memory=1g",
        "--memory-swap=1g",
        "--ulimit=nofile=1024:1024",
        "--tmpfs=/work:rw,exec,nosuid,nodev,size=256m,mode=0700,uid=65532,gid=65532",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
        "--workdir=/work",
        "--env=HOME=/work",
        f"--env=MAGEBENCH_PLAYER_NAME={player.name}",
        f"--env=MAGEBENCH_GAME_OBJECTIVE={player.objective}",
        f"--env=MAGEBENCH_GAME_TOOLS={json.dumps(player.tools)}",
    ]
    if player.inference is not None:
        args.append(f"--env=MAGEBENCH_MODEL={player.inference.model}")
        if player.inference.reasoning_effort is not None:
            args.append(f"--env=MAGEBENCH_REASONING_EFFORT={player.inference.reasoning_effort}")
    # Locally built images use the immutable ID from docker build --iidfile.
    if player.image.startswith("sha256:"):
        args.append("--pull=never")
    return [*args, "--entrypoint=python3", player.image, "-I", "-c", _ENTRYPOINT.read_text(), *player.command]


def _docker(env: dict[str, str], *args: str) -> str:
    try:
        result = subprocess.run(
            ["docker", *args], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError(f"docker {args[0]} timed out") from None
    if result.returncode != 0:
        raise RuntimeError(f"docker {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _save_output(stream: IO[bytes], path: Path) -> None:
    with stream, open(path, "wb", opener=lambda p, flags: os.open(p, flags, 0o600)) as output:
        while chunk := stream.read(65536):
            if output.tell() + len(chunk) > _MAX_OUTPUT:
                raise ValueError("External player exceeded terminal log limit")
            output.write(chunk)
            output.flush()


def _remove(env: dict[str, str], container_id: str, process: subprocess.Popen[bytes] | None) -> None:
    # Killing a Docker CLI alone can leave the container running. Remove
    # precisely the container we created, including on attach failure.
    try:
        _docker(env, "rm", "--force", "--volumes", container_id)
    finally:
        if process is not None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise TimeoutError("Docker attach did not exit after seat removal") from None


@dataclass
class DockerSeat:
    container_id: str
    process: subprocess.Popen[bytes]
    _workers: tuple[Future[None], ...] = field(repr=False)
    _resources: ExitStack = field(repr=False)

    @classmethod
    def launch(cls, player: ExternalPlayer, seat: Seat, game_dir: Path) -> DockerSeat:
        relay = SeatRelay.prepare(seat, player)
        with ExitStack() as resources:
            # An empty Docker config also prevents Docker injecting the host's
            # proxy settings (which may contain credentials) into the guest.
            home = resources.enter_context(TemporaryDirectory(prefix="magebench-docker-"))
            env = {"HOME": home, "PATH": os.environ["PATH"], "DOCKER_CONFIG": home}
            host, guest = socket.socketpair()
            resources.enter_context(host)
            with guest:
                pool = resources.enter_context(ThreadPoolExecutor(max_workers=2))
                container_id = _docker(env, *_create_args(player))
                process = None
                resources.callback(lambda: _remove(env, container_id, process))
                # VOLUME in an image creates a writable disk even with --read-only.
                # The two explicit tmpfs directories are separate from .Mounts.
                if json.loads(_docker(env, "inspect", "--format={{json .Mounts}}", container_id)):
                    raise ValueError("External player images must not declare volumes")
                process = subprocess.Popen(
                    ["docker", "start", "--attach", "--interactive", container_id],
                    env=env,
                    stdin=guest.fileno(),
                    stdout=guest.fileno(),
                    bufsize=0,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )
            assert process.stderr is not None
            workers = (
                pool.submit(asyncio.run, relay.run(host, game_dir)),
                pool.submit(_save_output, process.stderr, game_dir / f"{player.name}_external.log"),
            )
            return cls(container_id, process, workers, resources.pop_all())

    def check(self) -> None:
        for worker in self._workers:
            if worker.done():
                worker.result()

    def close(self) -> None:
        self._resources.close()
        self.check()
