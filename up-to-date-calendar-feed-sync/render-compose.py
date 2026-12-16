from pathlib import Path
from textwrap import indent

ROOT = Path(__file__).resolve().parent
script = (ROOT / "sync.py").read_text().replace("$", "$$")
header = """services:
  app_proxy:
    environment:
      APP_HOST: up-to-date-calendar-feed-sync_worker_1
      APP_PORT: 8080
      PROXY_AUTH_ADD: "true"

  worker:
    image: python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
    user: "1000:1000"
    init: true
    environment:
      RADICALE_PASSWORD: ${RADICALE_PASSWORD:-}
    entrypoint: ["python", "-u", "-c"]
    command:
      - |
"""
footer = """
    restart: unless-stopped
    read_only: true
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    tmpfs:
      - /tmp
    volumes:
      - ${APP_DATA_DIR}/data:/data
    networks:
      default: {}
      calendar_dav: {}

networks:
  default: {}
  calendar_dav:
    external: true
    name: umbrel-calendar-dav
"""
(ROOT / "docker-compose.yml").write_text(
    header + indent(script.rstrip(), "          ") + "\n" + footer
)
