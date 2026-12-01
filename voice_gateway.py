"""Loopback-only static frontend and scoped token endpoint."""
from aiohttp import web

from voice_config import ROOT, load_settings, web_settings
from voice_tokens import join_credentials, validate_ticket


@web.middleware
async def headers(request, handler):
    response = await handler(request)
    response.headers["Content-Security-Policy"] = (
        f"frame-ancestors {web_settings()[1]}; object-src 'none'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


async def join(request):
    if request.headers.get("Origin") != web_settings()[0]:
        raise web.HTTPForbidden()
    try:
        payload = await request.json()
        claims = validate_ticket(payload["ticket"])
    except (ValueError, KeyError, TypeError):
        raise web.HTTPForbidden() from None
    return web.json_response(join_credentials(claims), headers={"Cache-Control": "no-store"})


def create_app():
    app = web.Application(middlewares=[headers], client_max_size=4096)
    bundle = ROOT / "voice-web" / "dist"
    app.router.add_get("/", lambda _: web.FileResponse(bundle / "index.html"))
    app.router.add_get("/health", lambda _: web.json_response({"status": "ok"}))
    app.router.add_post("/join", join)
    app.router.add_static("/assets", bundle / "assets")
    return app


if __name__ == "__main__":
    load_settings()
    from urllib.parse import urlsplit

    web.run_app(create_app(), host="127.0.0.1", port=urlsplit(web_settings()[0]).port,
                access_log=None)
