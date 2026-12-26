"""`python -m ct_webapi`: serves the BFF on 127.0.0.1 at WEBAPI_PORT (default 8090).

Loopback only: the browser reaches the BFF through the Vite dev proxy, never directly.
"""

from __future__ import annotations

import uvicorn

from ct_webapi.app import create_app
from ct_webapi.config import Settings

HOST = "127.0.0.1"


def main() -> None:
    settings = Settings.from_env()
    app = create_app(settings)
    uvicorn.run(
        app, host=HOST, port=settings.port, log_level="info", access_log=False, proxy_headers=False
    )


if __name__ == "__main__":
    main()
