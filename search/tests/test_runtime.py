import asyncio
import socket

import httpx
import uvicorn

from search_service.app import create_app
from search_service.config import Settings


def test_http_server_starts_and_releases_its_socket() -> None:
    async def exercise() -> None:
        app = create_app(Settings(environment="test"))
        server = uvicorn.Server(
            uvicorn.Config(app, log_config=None, access_log=False, timeout_graceful_shutdown=2)
        )
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        if task.done():
                            await task
                            raise AssertionError("Server stopped before startup.")
                        await asyncio.sleep(0.01)
                async with httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=2
                ) as client:
                    for path, status in [("live", "UP"), ("ready", "READY")]:
                        response = await client.get(f"/health/{path}")
                        assert response.status_code == 200
                        assert response.json() == {"status": status, "service": "search-service"}
                        assert response.headers["X-Request-ID"]
            finally:
                server.should_exit = True
                async with asyncio.timeout(5):
                    await task
            assert app.state.health.started is False
            assert listener.fileno() == -1

    asyncio.run(exercise())
