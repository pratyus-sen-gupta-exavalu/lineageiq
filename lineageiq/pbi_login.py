"""Sign in to Power BI with your own account (device code) for PBI_COLLECTOR=fabric.

    python -m lineageiq.pbi_login

The refresh token is cached in .pbi_token_cache.bin (or PBI_TOKEN_CACHE); it is gitignored.
"""

from .collectors.fabric import SCOPE, user_app


def main() -> None:
    app, cache, path = user_app()
    flow = app.initiate_device_flow(scopes=[SCOPE])
    print(flow["message"], flush=True)
    res = app.acquire_token_by_device_flow(flow)
    if "access_token" not in res:
        raise SystemExit(f"Sign-in failed: {res.get('error_description')}")
    path.write_text(cache.serialize())
    print(f"Signed in as {res.get('id_token_claims', {}).get('preferred_username', '?')}; token cached in {path}")


if __name__ == "__main__":
    main()
