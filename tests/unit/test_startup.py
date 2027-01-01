"""The start of the server must not depend on hosts other than OpenProject."""

import os
import socket
import subprocess
import sys

import pytest


def test_start_makes_no_network_request(tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as proxy:
        address = f"http://127.0.0.1:{proxy.getsockname()[1]}"
        result = subprocess.run(
            [sys.executable, "-c", "from src.server import main; main()"],
            env={
                **os.environ,
                "HTTP_PROXY": address,
                "HTTPS_PROXY": address,
                "FASTMCP_HOME": str(tmp_path),
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
        proxy.setblocking(False)
        with pytest.raises(BlockingIOError):
            proxy.accept()
    assert result.returncode == 0
