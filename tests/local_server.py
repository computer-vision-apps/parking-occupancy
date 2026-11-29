"""Run an isolated Uvicorn subprocess with test-owned shutdown."""

from pathlib import Path
from sys import argv
from threading import Thread
from time import sleep

from uvicorn import Config, Server


def serve(port: int, stop_file: Path) -> None:
    server = Server(Config("backend.app:app", host="127.0.0.1", port=port, proxy_headers=False))

    def shutdown():
        while not stop_file.exists():
            sleep(0.05)
        server.should_exit = True

    Thread(target=shutdown, daemon=True).start()
    server.run()


if __name__ == "__main__":
    serve(int(argv[1]), Path(argv[2]))
