import re
from pathlib import Path

COMPOSE_FILE = Path(__file__).resolve().parent.parent / "docker-compose.yml"


def published_ports() -> list[str]:
    ports = []
    in_ports = False
    for line in COMPOSE_FILE.read_text().splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if stripped == "ports:":
            in_ports = True
            continue
        if in_ports:
            match = re.fullmatch(r"-\s*[\"']?([^\"'\s]+)[\"']?", stripped)
            if match:
                ports.append(match.group(1))
                continue
            in_ports = False
    return ports


def test_compose_publishes_ports_on_loopback_only():
    ports = published_ports()

    assert ports, "expected the api service to publish a port"
    for mapping in ports:
        assert mapping.startswith("127.0.0.1:"), f"{mapping} is reachable from other machines"
