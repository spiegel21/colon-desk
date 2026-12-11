"""python -m usdcrc_lab  ->  refresh MONEX from the BCCR API, build and open the lab."""
from __future__ import annotations

import argparse
import functools
import http.server
import sys
import webbrowser
from pathlib import Path

from . import bccr
from .build import build


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="usdcrc_lab", description=__doc__)
    ap.add_argument("--offline", action="store_true", help="skip the BCCR download, use data/monex.csv as is")
    ap.add_argument("--no-open", action="store_true", help="build site/index.html without opening a browser")
    ap.add_argument("--refresh", action="store_true", help="call the BCCR API even if it was called in the last hour")
    ap.add_argument("--out", type=Path, help="write the page here instead of calendar-lab/site/index.html")
    ap.add_argument("--serve", type=int, metavar="PORT", help="serve site/ on localhost:PORT instead of opening the file")
    a = ap.parse_args(argv)

    source = "bundled history (offline)"
    if not a.offline:
        try:
            source = bccr.update(force=a.refresh)
            print(source)
        except bccr.BCCRError as e:
            print(f"! {e}\n  Building from the data already in data/monex.csv.", file=sys.stderr)
            source = f"bundled history (BCCR update failed: {e})"

    print("Building the lab (the stop optimisation takes a few seconds)...")
    out = build(source, a.out)
    print(f"Wrote {out}")
    if a.serve:
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out.parent))
        url = f"http://localhost:{a.serve}/{out.name}"
        print(f"Serving on {url} (Ctrl+C to stop)")
        if not a.no_open:
            webbrowser.open(url)
        with http.server.ThreadingHTTPServer(("127.0.0.1", a.serve), handler) as srv:
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
    elif not a.no_open:
        webbrowser.open(out.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
