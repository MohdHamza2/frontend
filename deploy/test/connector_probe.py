"""Checks, without an account, that the cloud connectors talk to addresses that exist and expect what they send.

    cd backend && python ../deploy/test/connector_probe.py

Each connector's own first request is sent to the real service with a made-up token. The service must answer "not
authorised" (401, or 400 for a token exchange): the address, the method and the shape of the request were understood
and only the credential was refused. A 404 or 405 would mean the connector calls something that is not there.

This does not show that a sync works: that needs a real account (see DEPLOYMENT.md, Connectors).
"""
import os
import re
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="rag-probe-"))
sys.path.insert(0, str(Path.cwd()))
from app import connectors as c  # noqa: E402

real_token = c._token
results = []


def probe(name, fn, want):
    try:
        next(iter(fn()), None)
        got = "no error"
    except RuntimeError as e:
        got = (re.search(r"HTTP (\d+)", str(e)) or [None, str(e)[:80]])[1]
    results.append((name, got, got in want))
    print(f"{'ok  ' if got in want else 'FAIL'} {name}: {got}")


cfg = {"client_id": "probe", "tenant": "common", "site_id": "contoso.sharepoint.com", "path": ""}
# token endpoints, as the connector calls them with a refresh token
for kind in ("gdrive", "onedrive", "dropbox"):
    probe(f"{kind} token endpoint", lambda k=kind: [real_token(k, cfg, {"refresh_token": "made-up", "client_secret": "made-up"})], {"400", "401"})
# the first listing request of each source, with a made-up access token
c._token = lambda kind, cfg, secret: "made-up-token"
for kind in ("gdrive", "onedrive", "sharepoint", "dropbox"):
    probe(f"{kind} listing", lambda k=kind: c.SOURCES[k](cfg, {}), {"401"} | ({"400"} if kind == "dropbox" else set()))
probe("notion listing", lambda: c.SOURCES["notion"]({}, {"token": "made-up-token"}), {"401"})
try:
    c._download("made-up-token", f"{c.API['dropbox_content']}/files/download", "POST", headers={"Dropbox-API-Arg": '{"path": "id:x"}'})
    got = "no error"
except RuntimeError as e:
    got = (re.search(r"HTTP (\d+)", str(e)) or [None, str(e)[:80]])[1]
results.append(("dropbox download", got, got in {"400", "401"}))
print(f"{'ok  ' if got in {'400', '401'} else 'FAIL'} dropbox download: {got}")
sys.exit(0 if all(ok for _, _, ok in results) else 1)
