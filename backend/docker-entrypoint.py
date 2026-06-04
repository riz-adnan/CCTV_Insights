import http.client
import os
import socket
import sys
import time
from urllib.parse import urlparse


TIMEOUT_SECONDS = int(os.getenv("DOCKER_STARTUP_TIMEOUT", "60"))


def wait_for_tcp(name: str, host: str, port: int) -> None:
    deadline = time.monotonic() + TIMEOUT_SECONDS

    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=3):
                return
        except OSError:
            time.sleep(1)

    raise TimeoutError(f"Timed out waiting for {name} at {host}:{port}")


def wait_for_http(name: str, url: str) -> None:
    parsed = urlparse(url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = "/readyz"
    deadline = time.monotonic() + TIMEOUT_SECONDS

    if not host:
        raise ValueError(f"Invalid {name} URL: {url}")

    while time.monotonic() < deadline:
        connection_class = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection

        try:
            connection = connection_class(host, port, timeout=3)
            connection.request("GET", path)
            response = connection.getresponse()

            if response.status < 500:
                return
        except OSError:
            time.sleep(1)
        finally:
            try:
                connection.close()
            except UnboundLocalError:
                pass

    raise TimeoutError(f"Timed out waiting for {name} at {url}")


def mongo_host_port(uri: str) -> tuple[str, int] | None:
    parsed = urlparse(uri)

    if parsed.scheme == "mongodb+srv":
        return None

    if not parsed.hostname:
        raise ValueError(f"Invalid MongoDB URI: {uri}")

    return parsed.hostname, parsed.port or 27017


def main() -> None:
    mongo_target = mongo_host_port(os.getenv("MONGODB_URI", "mongodb://mongodb:27017"))

    if mongo_target is not None:
        mongo_host, mongo_port = mongo_target
        wait_for_tcp("MongoDB", mongo_host, mongo_port)

    wait_for_http("Qdrant", os.getenv("QDRANT_URL", "http://qdrant:6333"))

    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
