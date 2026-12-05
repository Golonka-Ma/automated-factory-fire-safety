"""Dashboard files served by Node-RED (P7): `docker compose --profile ui up -d node-red`.

Skipped when Node-RED is not reachable on port 1880 of `MQTT_HOST`.
"""

import urllib.error
import urllib.request

import pytest

from firesafety.common.config import Settings

pytestmark = pytest.mark.integration

NODE_RED_PORT = 1880


@pytest.fixture(scope="module")
def base_url() -> str:
    url = f"http://{Settings.from_env().mqtt_host}:{NODE_RED_PORT}"
    try:
        urllib.request.urlopen(url + "/", timeout=2.0).close()
    except (urllib.error.URLError, OSError):
        pytest.skip(f"Node-RED not reachable at {url}")
    return url


@pytest.mark.parametrize("path", ["/ui/index.html", "/ui/app.js", "/ui/style.css", "/ui/mqtt.min.js"])
def test_dashboard_file_is_served(base_url: str, path: str) -> None:
    with urllib.request.urlopen(base_url + path, timeout=5.0) as response:
        assert response.status == 200
        assert response.read()
