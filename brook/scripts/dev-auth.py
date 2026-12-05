"""Create a reusable Brook development key pair and access token."""

import argparse
import base64
import errno
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time

ISSUER = "https://brook.local"
AUDIENCE = "https://brook.local/api"
CLIENT_ID = "brook-local"
LIFETIME_SECONDS = 365 * 24 * 60 * 60
FILES = ("signing-key.pem", "public-key.pem", "access-token")


def base64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def write_token(signing_key, access_token):
    issued_at = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "kid": CLIENT_ID}
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "brook-local-user",
        "client_id": CLIENT_ID,
        "token_use": "access",
        "scope": "brook/chat",
        "iat": issued_at,
        "exp": issued_at + LIFETIME_SECONDS,
    }
    signing_input = b".".join(base64url(json.dumps(part).encode()) for part in (header, claims))
    signature = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", signing_key],
        input=signing_input,
        capture_output=True,
        check=True,
    ).stdout
    access_token.write_bytes(b".".join((signing_input, base64url(signature))) + b"\n")


def create_credentials(directory, renew):
    if all((directory / name).is_file() for name in FILES):
        if renew:
            with TemporaryDirectory(dir=directory, prefix=".token-") as workdir:
                replacement = Path(workdir) / "access-token"
                write_token(directory / "signing-key.pem", replacement)
                replacement.replace(directory / "access-token")
        return
    if directory.exists():
        raise SystemExit(f"Incomplete development credentials at {directory}")

    with TemporaryDirectory(dir=directory.parent, prefix=".dev-auth-") as workdir:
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

        write_token(signing_key, access_token)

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
    args = parser.parse_args()
    os.umask(0o077)
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    directory = config_home / "brook" / "dev-auth"
    directory.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    create_credentials(directory, args.renew)
    print(f"Brook development credentials are ready in {directory}")


if __name__ == "__main__":
    main()
