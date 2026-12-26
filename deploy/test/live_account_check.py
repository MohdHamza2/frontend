"""What have real accounts proved on a running deployment? Run it after connecting them.

    RAG_API_KEY=rk_... backend/.venv/Scripts/python deploy/test/live_account_check.py [--base http://localhost:3100] [--expect entra google okta scim gdrive onedrive sharepoint dropbox notion confluence]

Reads, with an admin API key, what the deployment itself recorded: sign-ins through each sign-on provider (audit log),
accounts a directory created or switched off over SCIM, and each connector's last sync with what it listed, added and
could not read, and how many of its documents carry permissions copied from the source. It changes nothing and signs
nobody in: the sign-in, the Connect button and the directory's provisioning are done by a person first (steps in
DEPLOYMENT.md, "Checks that need your accounts"). --expect makes it fail unless each named item is proved.
"""
import argparse
import os

import httpx

HOSTED = {"entra": "login.microsoftonline.com", "google": "accounts.google.com", "okta": ".okta.com"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:3100")
    ap.add_argument("--expect", nargs="*", default=[])
    a = ap.parse_args()
    c = httpx.Client(base_url=a.base.rstrip("/") + "/api/v1", headers={"X-API-Key": os.environ["RAG_API_KEY"]}, timeout=60)
    get = lambda path, **params: c.get(path, params=params).raise_for_status().json()  # noqa: E731
    proved = set()

    ident = get("/admin/identity")
    print(f"public address: {ident['public_url'] or 'NOT SET (single sign-on and Connect buttons need PUBLIC_URL)'}")
    logins = get("/admin/audit", action="auth.sso_login", limit=500)
    for p in ident["providers"]:
        mine = [x for x in logins if x["detail"].get("provider") == p["id"]]
        people = sorted({x["target"] for x in mine})
        print(f"sign-on provider {p['label']!r} ({p['kind']}, {'on' if p['enabled'] else 'off'}): {len(mine)} sign-ins by {len(people)} people" + (f", last {mine[0]['created']}" if mine else ""))
        for name, host in HOSTED.items():
            if mine and host in (p.get("issuer") or ""):
                proved.add(name)
    scim = [x for x in get("/admin/audit", action="scim.", limit=500)] + get("/admin/audit", action="identity.deprovision", limit=500)
    kinds = sorted({x["action"] for x in scim})
    print(f"SCIM: {'token set' if ident['scim']['enabled'] else 'no token'}; {len(scim)} recorded changes {kinds}")
    if any(x["action"] == "scim.user_create" for x in scim):
        proved.add("scim")

    for k in get("/connectors"):
        docs = [d for d in get("/documents", workspace_id=k["workspace_id"]) if d.get("connector_id") == k["id"]] if k["status"] == "idle" else []
        restricted = sum(1 for d in docs if d.get("acl") not in (None, [], ["org"]))
        s = k["stats"] or {}
        print(f"connector {k['name']!r} ({k['kind']}): {'connected' if k['connected'] else 'NOT connected'}, {k['status']}, last sync {k['last_sync']}, "
              f"listed {s.get('listed', 0)}, failed {s.get('failed', 0)}, documents this key can read {len(docs)}, of those with copied permissions {restricted}" + (f", error: {k['error']}" if k["error"] else ""))
        if k["connected"] and k["status"] == "idle" and k["last_sync"] and s.get("listed", 0) > 0 and not s.get("failed"):
            proved.add(k["kind"])

    missing = [e for e in a.expect if e not in proved]
    print(f"proved by real accounts: {sorted(proved) or 'nothing yet'}")
    if missing:
        raise SystemExit(f"NOT YET PROVED: {missing}")
    print("LIVE ACCOUNT CHECK DONE")


if __name__ == "__main__":
    main()
