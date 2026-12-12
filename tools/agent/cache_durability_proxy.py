#!/usr/bin/env python3
"""A TCP proxy that can break a database connection on command.

Sits between BOW and a throwaway database so the cache durability loop can
make the source misbehave at a chosen moment, without touching the database:

    python tools/agent/cache_durability_proxy.py \\
        --listen 15432 --target 127.0.0.1:5432 --control 15499

Control it over HTTP on the control port (loopback only):

    GET /pass                 forward normally (the default)
    GET /drop                 cut every open connection now, then forward normally
    GET /drop?after=N&times=K cut each of the next K connections once N bytes
                              have come back from the database, then forward
                              normally again (so a retry can succeed)
    GET /stall                stop forwarding in both directions, connections
                              stay open (a source that went silent); /pass resumes
    GET /refuse               cut every open connection and close new ones at once
                              (a source that is down)
    GET /status               JSON: mode, open connections, bytes forwarded

Only ever point it at a disposable database.
"""
import argparse
import asyncio
import json
from urllib.parse import parse_qs, urlparse

state = {"mode": "pass", "after": 0, "times": 0, "armed": 0, "connections": 0, "bytes_back": 0, "dropped": 0}
open_writers: set = set()
resumed = asyncio.Event()
resumed.set()


def _close(*writers) -> None:
    for w in writers:
        try:
            w.transport.abort()
        except Exception:
            pass
        open_writers.discard(w)


async def _pump(reader, writer, other_writer, back: bool, counter: dict) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            await resumed.wait()
            if back:
                # Counted from the moment the cut was armed: a pooled
                # connection has carried gigabytes before that.
                if counter["armed"] != state["armed"]:
                    counter.update(n=0, armed=state["armed"], cut=False)
                counter["n"] += len(data)
                state["bytes_back"] += len(data)
                if state["mode"] == "drop_after" and counter["n"] >= state["after"] and not counter["cut"]:
                    counter["cut"] = True
                    state["dropped"] += 1
                    state["times"] -= 1
                    if state["times"] <= 0:
                        state["mode"] = "pass"
                    break
            writer.write(data)
            await writer.drain()
    except Exception:
        pass
    finally:
        _close(writer, other_writer)


async def _client(target, reader, writer) -> None:
    if state["mode"] == "refuse":
        _close(writer)
        return
    try:
        up_reader, up_writer = await asyncio.open_connection(*target)
    except Exception:
        _close(writer)
        return
    state["connections"] += 1
    open_writers.update((writer, up_writer))
    counter = {"n": 0, "cut": False, "armed": state["armed"]}
    await asyncio.gather(
        _pump(reader, up_writer, writer, False, counter),
        _pump(up_reader, writer, up_writer, True, counter),
    )


async def _control(reader, writer) -> None:
    try:
        line = (await reader.readline()).decode(errors="replace")
        url = urlparse(line.split(" ")[1] if " " in line else "/status")
        args = {k: v[0] for k, v in parse_qs(url.query).items()}
        command = url.path.strip("/") or "status"
        if command == "pass":
            state["mode"] = "pass"
            resumed.set()
        elif command == "drop":
            resumed.set()
            if "after" in args:
                state.update(mode="drop_after", after=int(args["after"]), times=int(args.get("times", 1)),
                             armed=state["armed"] + 1)
            else:
                state["mode"] = "pass"
                state["dropped"] += len(open_writers) // 2
                _close(*list(open_writers))
        elif command == "stall":
            state["mode"] = "stall"
            resumed.clear()
        elif command == "refuse":
            state["mode"] = "refuse"
            resumed.set()
            _close(*list(open_writers))
        body = json.dumps({**state, "open": len(open_writers) // 2}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                     + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
        await writer.drain()
    finally:
        writer.close()


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--listen", type=int, required=True)
    p.add_argument("--target", required=True, help="host:port of the real database")
    p.add_argument("--control", type=int, required=True)
    a = p.parse_args()
    host, port = a.target.rsplit(":", 1)
    target = (host, int(port))
    proxy = await asyncio.start_server(lambda r, w: _client(target, r, w), "127.0.0.1", a.listen)
    control = await asyncio.start_server(_control, "127.0.0.1", a.control)
    print(f"proxy :{a.listen} -> {a.target}, control :{a.control}", flush=True)
    async with proxy, control:
        await asyncio.gather(proxy.serve_forever(), control.serve_forever())


if __name__ == "__main__":
    asyncio.run(main())
