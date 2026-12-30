"""Commands the Home Assistant Supervisor runs in the add-on before and after a backup.

``config.yaml`` names them as ``backup_pre`` and ``backup_post``. If a command fails, the Supervisor
fails the backup of the add-on. It drops the output of a command that succeeds, so EOS logs what the
user has to know. Loads no other part of EOS, so it starts quickly.
"""

import json
import sys
import time
from http.client import HTTPException
from typing import Any
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from akkudoktoreos.server.containerhealthcheck import published_port

# Longer than EOS waits for running writes (DRAIN_SECONDS)
TIMEOUT_SECONDS = 45
RESUME_TIMEOUT_SECONDS = 5
# The add-on runs, so EOS starts if it does not answer: it waits for its port, then loads its data.
START_SECONDS = 150
RETRY_SECONDS = 1
# What request_server() raises if the server does not confirm the action
UNCONFIRMED = (HTTPException, KeyError, OSError, ValueError)


def request_server(action: str, timeout: float) -> dict[str, Any]:
    """Send the action to the server and return its answer.

    Raises:
        HTTPException, KeyError, OSError, ValueError: If the server does not confirm it.
    """
    request = Request(  # noqa: S310
        f"http://127.0.0.1:{published_port()}/v1/admin/database/{action}", method="POST"
    )
    # The server is always local and must not be reached by HTTP_PROXY of the container.
    with build_opener(ProxyHandler({})).open(request, timeout=timeout) as response:
        return json.load(response)


def no_server(error: Exception) -> bool:
    """Return whether the error means that no server listens."""
    reason = error.reason if isinstance(error, URLError) else error
    return isinstance(reason, (ConnectionRefusedError, FileNotFoundError))


def pause() -> int:
    """Pause the database writes, also of a server that starts."""
    give_up = time.monotonic() + START_SECONDS
    while True:
        try:
            request_server("pause", TIMEOUT_SECONDS)
            return 0
        except UNCONFIRMED as error:
            if no_server(error):
                if time.monotonic() < give_up:
                    time.sleep(RETRY_SECONDS)
                    continue
                print(
                    f"EOS did not answer within {START_SECONDS} s, backup without a pause. If EOS "
                    f"starts during the backup, the database in it can be damaged: {error}",
                    file=sys.stderr,
                )
                return 0
            print(f"EOS database pause failed: {error}", file=sys.stderr)
        # The server may still handle the request. The Supervisor cancels the backup.
        try:
            request_server("resume", RESUME_TIMEOUT_SECONDS)
        except UNCONFIRMED as error:
            print(f"EOS database resume failed: {error}", file=sys.stderr)
        return 1


def resume() -> int:
    """End the pause. Never fails a good backup, as EOS also ends the pause by itself."""
    try:
        if not request_server("resume", TIMEOUT_SECONDS)["resumed"]:
            print("EOS did not pause until the end of the backup, see its log.", file=sys.stderr)
    except UNCONFIRMED as error:
        print(f"EOS database resume failed: {error}", file=sys.stderr)
    return 0


def main(arguments: list[str]) -> int:
    """Pause or resume the database writes of the running EOS server.

    Args:
        arguments: ``["pause"]`` or ``["resume"]``.

    Returns:
        The exit code. A pause that EOS does not confirm is a failure: the database in the backup
        could be damaged. If EOS does not start, the backup goes on with a message.
    """
    if arguments == ["pause"]:
        return pause()
    if arguments == ["resume"]:
        return resume()
    print("Usage: addonbackup pause|resume", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
