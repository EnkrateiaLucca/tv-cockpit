#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["websockets"]
# ///
"""profile_tv.py — measure Cockpit's real frame timing and paint cost on the TV.

Needs the LG inspector tunnel running (it prints nothing, so find its port):
    npx -p @webos-tools/cli ares-inspect -d lgtv -a com.tvcockpit.app
    uv run profile_tv.py <port>

Drives real remote key events for ~6 s (focus visibly moves in Cockpit on the TV),
records requestAnimationFrame intervals plus a Chromium trace, and prints:
frame pacing, effective FPS, and time spent painting/rasterising/laying out.
"""
import asyncio
import json
import statistics
import sys
import urllib.request

import websockets

KEYS = [39] * 5 + [37] * 5 + [40, 39, 39, 38, 37, 37] + [39] * 3 + [37] * 3  # right/left/down/up
GAP = 0.25
CATS = ("devtools.timeline,disabled-by-default-devtools.timeline,"
        "disabled-by-default-devtools.timeline.frame,benchmark")


async def run(port: int, probe_css=None):
    page = next(t for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                if t.get("type") == "page")
    async with websockets.connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
        pending, events, done, n = {}, [], asyncio.Event(), [0]

        async def reader():
            async for raw in ws:
                m = json.loads(raw)
                if m.get("id") in pending:
                    pending.pop(m["id"]).set_result(m.get("result", {}))
                elif m.get("method") == "Tracing.dataCollected":
                    events.extend(m["params"]["value"])
                elif m.get("method") == "Tracing.tracingComplete":
                    done.set()

        async def cdp(method, params=None):
            n[0] += 1
            fut = asyncio.get_running_loop().create_future()
            pending[n[0]] = fut
            await ws.send(json.dumps({"id": n[0], "method": method, "params": params or {}}))
            return await asyncio.wait_for(fut, 30)

        rd = asyncio.create_task(reader())
        if probe_css is not None:  # live experiment: swap in CSS overrides, no reinstall needed
            await cdp("Runtime.evaluate", {"expression":
                "(document.getElementById('__probe')||document.head.appendChild(Object.assign("
                f"document.createElement('style'),{{id:'__probe'}}))).textContent={json.dumps(probe_css)};0"})
            await asyncio.sleep(1)
        await cdp("Tracing.start", {"categories": CATS, "transferMode": "ReportEvents"})
        await cdp("Runtime.evaluate", {"expression":
            "window.__f=[];window.__run=true;(function t(ts){__f.push(ts);if(__run)requestAnimationFrame(t)})(performance.now());0"})
        for k in KEYS:
            for typ in ("rawKeyDown", "keyUp"):
                await cdp("Input.dispatchKeyEvent", {"type": typ, "windowsVirtualKeyCode": k, "nativeVirtualKeyCode": k})
            await asyncio.sleep(GAP)
        res = await cdp("Runtime.evaluate", {"expression": "__run=false;JSON.stringify(__f)", "returnByValue": True})
        await cdp("Tracing.end")
        await asyncio.wait_for(done.wait(), 60)
        rd.cancel()

    ts = json.loads(res["result"]["value"])
    d = sorted(b - a for a, b in zip(ts, ts[1:]))
    window_s = (ts[-1] - ts[0]) / 1000
    print(f"rAF frames: {len(d)} in {window_s:.1f}s  -> {len(d) / window_s:.1f} fps (main thread)")
    print(f"frame interval: median {statistics.median(d):.1f} ms, p95 {d[int(len(d) * .95)]:.1f} ms, "
          f"max {d[-1]:.1f} ms, missed 60Hz (>20ms): {100 * sum(x > 20 for x in d) / len(d):.0f}%")

    tot = {}
    draws = 0
    for e in events:
        name = e.get("name")
        if name == "DrawFrame":
            draws += 1
        if e.get("ph") == "X" and name in ("Paint", "RasterTask", "Layout", "UpdateLayoutTree",
                                           "UpdateLayerTree", "Layerize", "PrePaint", "FunctionCall"):
            tot[name] = tot.get(name, 0) + e.get("dur", 0) / 1000
    if draws:
        print(f"compositor frames drawn: {draws} -> {draws / window_s:.1f} fps on screen")
    print("time spent (ms): " + ", ".join(f"{k} {v:.0f}" for k, v in sorted(tot.items(), key=lambda x: -x[1])))


if __name__ == "__main__":
    # optional 2nd arg: CSS overrides to inject first ("" clears a previous probe)
    asyncio.run(run(int(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else None))
