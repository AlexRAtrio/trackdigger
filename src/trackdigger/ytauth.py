"""Sign in to YouTube (Google OAuth for desktop apps) so TrackDigger can fill a trial playlist.

The standard "installed app" flow: PKCE, a one-shot listener on 127.0.0.1, and the system
browser. The only permission asked for is managing your YouTube playlists. Tokens are stored in
the settings folder (never in the library or the repo) and can be revoked at
https://myaccount.google.com/permissions.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from platformdirs import user_config_dir

from .config import APP_NAME, Settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/youtube"
LOGIN_TIMEOUT = 300  # seconds to finish signing in


def credential_paths() -> list[Path]:
    """Where TrackDigger looks for the Google OAuth client JSON (first one found wins)."""
    paths = []
    if os.environ.get("TRACKDIGGER_CREDENTIALS"):
        paths.append(Path(os.environ["TRACKDIGGER_CREDENTIALS"]).expanduser())
    paths.append(Path.cwd() / ".credentials")
    paths.append(Path(user_config_dir(APP_NAME, appauthor=False)) / ".credentials")
    return paths


def client_credentials(settings: Settings, paths: list[Path] | None = None) -> tuple[str, str, str]:
    """(client id, client secret, where it came from). Empty strings if not set up.

    Read from the JSON file Google lets you download for a Desktop app client, saved as
    ``.credentials`` (see :func:`credential_paths`), or from the fields in Settings.
    """
    for path in paths or credential_paths():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        data = data.get("installed") or data.get("web") or data
        if isinstance(data, dict) and data.get("client_id") and data.get("client_secret"):
            return data["client_id"], data["client_secret"], str(path)
    if settings.google_client_id and settings.google_client_secret:
        return settings.google_client_id, settings.google_client_secret, "Settings"
    return "", "", ""


class AuthError(Exception):
    """Sign-in is missing or no longer valid: the user needs to connect YouTube again."""


def default_token_path() -> Path:
    return Path(user_config_dir(APP_NAME, appauthor=False)) / "youtube-token.json"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class YouTubeAuth:
    def __init__(
        self,
        settings: Settings,
        token_path: Path | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        self.settings = settings
        self.path = token_path or default_token_path()
        self.transport = transport
        self.login_error = ""
        self.logging_in = False

    # state -------------------------------------------------------------------------------

    @property
    def configured(self) -> bool:
        return bool(client_credentials(self.settings)[0])

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        tmp.replace(self.path)

    @property
    def connected(self) -> bool:
        return bool(self._load().get("refresh_token"))

    def disconnect(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()

    # tokens ------------------------------------------------------------------------------

    def _post_token(self, data: dict) -> dict:
        client = httpx.Client(timeout=20, transport=self.transport)
        client_id, client_secret, _ = client_credentials(self.settings)
        r = client.post(
            TOKEN_URL, data={**data, "client_id": client_id, "client_secret": client_secret}
        )
        body = r.json() if r.content else {}
        if r.status_code != 200:
            if body.get("error") == "invalid_grant":
                raise AuthError(
                    "YouTube sign-in expired (Google ends it after 7 days while the app is in "
                    "Testing mode). Connect YouTube again."
                )
            raise AuthError(
                f"Google refused the request: {body.get('error_description') or r.text[:200]}"
            )
        return body

    def access_token(self) -> str:
        tok = self._load()
        if not tok.get("refresh_token"):
            raise AuthError("YouTube isn't connected yet.")
        if tok.get("access_token") and tok.get("expires_at", 0) > time.time() + 60:
            return tok["access_token"]
        try:
            fresh = self._post_token(
                {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]}
            )
        except AuthError as e:
            if "expired" in str(e):
                self.disconnect()
            raise
        tok["access_token"] = fresh["access_token"]
        tok["expires_at"] = time.time() + int(fresh.get("expires_in", 3600))
        self._save(tok)
        return tok["access_token"]

    # signing in --------------------------------------------------------------------------

    def start_login(self, return_url: str) -> str:
        """Start listening for Google's redirect and return the page to send the browser to."""
        if not self.configured:
            raise AuthError(
                "No Google credentials found. Save the JSON from Google Cloud as .credentials "
                "(see docs/recommendations.md)."
            )
        verifier = _b64(secrets.token_bytes(48))
        state = secrets.token_urlsafe(16)
        auth = self
        outcome: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence
                pass

            def do_GET(self):
                q = parse_qs(urlparse(self.path).query)
                if "code" not in q and "error" not in q:
                    self.send_response(404)
                    self.end_headers()
                    return
                outcome.update({k: v[0] for k, v in q.items()})
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    f'<meta http-equiv="refresh" content="0;url={return_url}">'
                    f'<p>Done. <a href="{return_url}">Back to TrackDigger</a></p>'.encode()
                )

        server = HTTPServer(("127.0.0.1", 0), Handler)
        redirect = f"http://127.0.0.1:{server.server_port}"

        def wait() -> None:
            auth.logging_in, auth.login_error = True, ""
            server.timeout = 1
            deadline = time.time() + LOGIN_TIMEOUT
            try:
                while not outcome and time.time() < deadline:
                    server.handle_request()
                if not outcome:
                    auth.login_error = "Sign-in timed out. Press Connect YouTube to try again."
                elif outcome.get("error"):
                    auth.login_error = f"Google said: {outcome['error']}"
                elif outcome.get("state") != state:
                    auth.login_error = "Sign-in was refused (state mismatch). Try again."
                else:
                    body = auth._post_token(
                        {
                            "grant_type": "authorization_code",
                            "code": outcome["code"],
                            "code_verifier": verifier,
                            "redirect_uri": redirect,
                        }
                    )
                    if not body.get("refresh_token"):
                        raise AuthError(
                            "Google sent no refresh token. Remove TrackDigger at "
                            "myaccount.google.com/permissions and connect again."
                        )
                    if SCOPE not in body.get("scope", "").split():
                        raise AuthError("The YouTube permission wasn't granted. Try again.")
                    auth._save(
                        {
                            "refresh_token": body["refresh_token"],
                            "access_token": body["access_token"],
                            "expires_at": time.time() + int(body.get("expires_in", 3600)),
                        }
                    )
            except AuthError as e:
                auth.login_error = str(e)
            finally:
                server.server_close()
                auth.logging_in = False

        # Flag it now so the page that opens right after already shows "waiting".
        self.logging_in = True
        threading.Thread(target=wait, daemon=True).start()
        return (
            AUTH_URL
            + "?"
            + urlencode(
                {
                    "client_id": client_credentials(self.settings)[0],
                    "redirect_uri": redirect,
                    "response_type": "code",
                    "scope": SCOPE,
                    "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
                    "code_challenge_method": "S256",
                    "state": state,
                    "access_type": "offline",
                    "prompt": "consent",
                }
            )
        )
