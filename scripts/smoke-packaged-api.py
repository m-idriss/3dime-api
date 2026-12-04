"""Start the packaged API on loopback and exercise credential-free routes."""
import json
import os
import secrets
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, ProxyHandler


def get_json(opener, base_url, route, expected_status):
    try:
        response = opener.open(base_url + route, timeout=2)
    except HTTPError as error:
        response = error
    with response:
        if response.status != expected_status:
            raise RuntimeError(f"{route}: expected HTTP {expected_status}, got {response.status}")
        return json.load(response)


def smoke(jar):
    # Choose a port on loopback to avoid using a live API or a fixed port.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    opener = build_opener(ProxyHandler({}))
    log = jar.parent / "packaged-api-smoke.log"
    # Start with a minimal environment: no provider credentials or .env file.
    env = {key: os.environ[key] for key in ("PATH", "JAVA_HOME") if key in os.environ}
    env.update(
        GEMINI_MODEL="smoke-test-only",
        GEMINI_BASE_MESSAGE="smoke-test-only",
        GEMINI_SYSTEM_PROMPT="smoke-test-only",
        NOTION_TOKEN="smoke-test-only",
        NOTION_TRACKING_DB_ID="smoke-test-only",
        ADMIN_PASSWORD_HASH=secrets.token_hex(16),
        AUTH_SESSION_ENCRYPTION_KEY=secrets.token_urlsafe(32),
    )
    with log.open("w", encoding="utf-8") as output:
        server = subprocess.Popen(
            [
                "java",
                "-Dquarkus.profile=test",
                "-Ddotenv.enabled=false",
                "-Dquarkus.http.host=127.0.0.1",
                f"-Dquarkus.http.port={port}",
                "-Dquarkus.otel.sdk.disabled=true",
                "-jar",
                str(jar),
            ],
            cwd=jar.parent,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 40
            while True:
                if server.poll() is not None:
                    raise RuntimeError(f"Packaged API exited with code {server.returncode}; see {log}")
                try:
                    health = get_json(opener, base_url, "/health/live", 200)
                except (URLError, TimeoutError):
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"Packaged API did not start; see {log}") from None
                    time.sleep(0.25)
                    continue
                if health.get("status") != "UP":
                    raise RuntimeError("Packaged API liveness did not report UP")
                break

            plans = get_json(opener, base_url, "/v1/converter/plans", 200)
            plan_ids = {plan["plan"] for plan in plans}
            if not {"FREE", "PLUS"} <= plan_ids:
                raise RuntimeError("Packaged API did not return the FREE and PLUS plans")
            failure = get_json(
                opener, base_url, "/v1/converter/quota-status?userId=synthetic-smoke", 401
            )
            if failure.get("errorCode") != "AUTHENTICATION_REQUIRED":
                raise RuntimeError("Packaged API did not return the expected authentication error")
            print("Packaged API: liveness, public plans and authentication checks passed.")
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: smoke-packaged-api.py path/to/runner.jar")
    jar_path = Path(sys.argv[1]).resolve(strict=True)
    smoke(jar_path)
