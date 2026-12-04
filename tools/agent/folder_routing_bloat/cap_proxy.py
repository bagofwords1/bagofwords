"""Record every Messages API request body (no headers -> no key) then forward to Anthropic."""
import json, os, sys, time, itertools
import aiohttp
from aiohttp import web
OUT = sys.argv[1]; PORT = int(sys.argv[2])
seq = itertools.count(1)
async def handle(req):
    body = await req.read()
    n = next(seq)
    if req.path.endswith("/messages"):
        with open(os.path.join(OUT, f"{int(time.time()*1000)}_{n:04d}.json"), "wb") as f:
            f.write(body)
    hdrs = {k: v for k, v in req.headers.items() if k.lower() not in ("host", "content-length", "accept-encoding")}
    async with aiohttp.ClientSession(trust_env=True) as s:
        async with s.request(req.method, "https://api.anthropic.com" + req.path_qs, headers=hdrs, data=body) as up:
            resp = web.StreamResponse(status=up.status, headers={k: v for k, v in up.headers.items()
                if k.lower() not in ("content-length", "transfer-encoding", "content-encoding", "connection")})
            await resp.prepare(req)
            async for chunk in up.content.iter_any():
                await resp.write(chunk)
            await resp.write_eof()
            return resp
app = web.Application(client_max_size=200*1024*1024)
app.router.add_route("*", "/{tail:.*}", handle)
web.run_app(app, host="127.0.0.1", port=PORT, print=None)
