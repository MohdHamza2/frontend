"""Does the app accept the discovery documents and signing keys that hosted identity providers really publish?

    backend/.venv/Scripts/python deploy/test/oidc_discovery_check.py [issuer ...]

Reads, with the app's own code and rules (HTTPS only, the issuer must match, keys must parse), the public discovery
document and keys of Google and of a Microsoft Entra ID tenant, plus any issuer given on the command line (an Okta
organization: https://<org>.okta.com). It needs no account: these documents are public. It does not sign anybody in;
a full sign-in at a hosted provider needs an application registered there.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="ragoidc-"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from app import sso  # noqa: E402

ISSUERS = {"Google": "https://accounts.google.com",
           "Microsoft Entra ID (Microsoft's own tenant)": "https://login.microsoftonline.com/72f988bf-86f1-41af-91ab-2d7cd011db47/v2.0"}


def main():
    failed = 0
    for name, issuer in {**ISSUERS, **{a: a for a in sys.argv[1:]}}.items():
        p = sso.P("check", None, issuer=issuer, client_id="not-registered")
        try:
            found = sso.provider(p)
            doc, keys = found["doc"], found["keys"]
            assert doc["authorization_endpoint"].startswith("https://") and doc["token_endpoint"].startswith("https://") and keys
            algs = sorted({k.algorithm_name for k in keys if getattr(k, "algorithm_name", None)}) or "?"
            try:
                sso.verify_id_token("eyJhbGciOiJSUzI1NiIsImtpZCI6Im5vbmUifQ.e30.c2ln", "n", p)  # a token nobody signed
                raise AssertionError("an unsigned token was accepted")
            except sso.Refused:
                pass
            print(f"ok: {name}: issuer matches, {len(keys)} signing keys ({algs}), endpoints on HTTPS, a made-up token is refused")
        except (sso.Refused, AssertionError, KeyError) as e:
            failed += 1
            print(f"FAILED: {name} ({issuer}): {type(e).__name__} {e}")
    print("Not covered here: Microsoft's shared issuers (/common, /organizations) are refused on purpose, because their discovery document names a placeholder issuer; use the tenant's own.")
    raise SystemExit("OIDC DISCOVERY CHECK FAILED" if failed else "OIDC DISCOVERY CHECK PASSED")


if __name__ == "__main__":
    main()
