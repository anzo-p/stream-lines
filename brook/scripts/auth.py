"""Create a reusable Brook key pair and an access token, for a local Brook or a deployed one."""

import argparse
import base64
import errno
import json
import os
from dataclasses import dataclass
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time

FILES = ("signing-key.pem", "public-key.pem", "access-token")


@dataclass(frozen=True)
class Issuer:
    """Who signs the tokens, as the Brook that checks them expects."""

    url: str
    audience: str
    client_id: str
    subject: str
    lifetime_seconds: int


LOCAL = Issuer("https://brook.local", "https://brook.local/api", "brook-local", "brook-local-user", 24 * 60 * 60)


def deployed(domain):
    # The same values as brookTokenIssuer in infra/lib/experience/main-stack.ts
    return Issuer(f"https://{domain}", f"https://{domain}/api", "brook-cli", "brook-owner", 60 * 60)


def base64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def write_token(issuer, signing_key, access_token):
    issued_at = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "kid": issuer.client_id}
    claims = {
        "iss": issuer.url,
        "aud": issuer.audience,
        "sub": issuer.subject,
        "client_id": issuer.client_id,
        "token_use": "access",
        "scope": "brook/chat",
        "iat": issued_at,
        "exp": issued_at + issuer.lifetime_seconds,
    }
    signing_input = b".".join(base64url(json.dumps(part).encode()) for part in (header, claims))
    signature = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", signing_key],
        input=signing_input,
        capture_output=True,
        check=True,
    ).stdout
    access_token.write_bytes(b".".join((signing_input, base64url(signature))) + b"\n")


def create_credentials(issuer, directory, renew):
    if all((directory / name).is_file() for name in FILES):
        if renew:
            with TemporaryDirectory(dir=directory, prefix=".token-") as workdir:
                replacement = Path(workdir) / "access-token"
                write_token(issuer, directory / "signing-key.pem", replacement)
                replacement.replace(directory / "access-token")
        return
    if directory.exists():
        raise SystemExit(f"Incomplete credentials at {directory}")

    with TemporaryDirectory(dir=directory.parent, prefix=".auth-") as workdir:
        staging = Path(workdir) / "credentials"
        staging.mkdir(mode=0o700)
        signing_key, public_key, access_token = (staging / name for name in FILES)
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt",
             "rsa_keygen_bits:2048", "-out", signing_key],
            check=True,
        )
        subprocess.run(
            ["openssl", "pkey", "-in", signing_key, "-pubout", "-out", public_key],
            check=True,
        )

        write_token(issuer, signing_key, access_token)

        try:
            staging.rename(directory)
        except OSError as error:
            if error.errno not in (errno.EEXIST, errno.ENOTEMPTY) or not all(
                (directory / name).is_file() for name in FILES
            ):
                raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--renew", action="store_true", help="Issue a new access token with the existing key")
    parser.add_argument("--domain", help="The deployed Brook's domain, such as brook.example.com. Tokens last an hour.")
    args = parser.parse_args()
    os.umask(0o077)
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if args.domain:
        issuer, directory = deployed(args.domain), config_home / "brook" / args.domain
    else:
        issuer, directory = LOCAL, config_home / "brook" / "dev-auth"
    directory.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    create_credentials(issuer, directory, args.renew)
    print(f"Brook credentials are ready in {directory}")


if __name__ == "__main__":
    main()
