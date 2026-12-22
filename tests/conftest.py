import asyncio
import os
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest_asyncio


ROOT = Path(__file__).resolve().parents[1]


@pytest_asyncio.fixture
async def logistics_url(tmp_path):
    # Let the OS choose a free port, so another local service need not be stopped.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log_path = tmp_path / "logistics.log"

    with log_path.open("w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "refund.logistics", "--port", str(port)],
            cwd=ROOT,
            env={**os.environ, "REFUND_CUSTOMER_ID": "CU001"},
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = asyncio.get_running_loop().time() + 15
            async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
                while asyncio.get_running_loop().time() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(log_path.read_text())
                    try:
                        response = await client.get(f"{url}/.well-known/agent-card.json")
                        if response.status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise RuntimeError(f"Logistics startup timed out:\n{log_path.read_text()}")
            yield url
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
