"""Minimal Blizzard Game Data API client for WoW: Forever (standard library only)."""

from __future__ import annotations

import base64
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

OAUTH_URL = "https://oauth.battle.net/token"


class ApiError(RuntimeError):
    pass


class BlizzardApi:
    def __init__(self, region: str = "eu", locale: str = "en_GB",
                 client_id: str | None = None, client_secret: str | None = None):
        self.region = region
        self.locale = locale
        self.base = f"https://{region}.api.blizzard.com"
        self.client_id = client_id or os.environ.get("BLIZZARD_CLIENT_ID", "")
        self.client_secret = client_secret or os.environ.get("BLIZZARD_CLIENT_SECRET", "")
        self._token: str | None = None
        self._token_expires = 0.0

    def token(self) -> str:
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        if not self.client_id or not self.client_secret:
            raise ApiError("Set BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET.")
        auth = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        req = urllib.request.Request(
            OAUTH_URL,
            data=b"grant_type=client_credentials",
            headers={"Authorization": f"Basic {auth}",
                     "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        data = self._send_json(req)
        self._token = data["access_token"]
        self._token_expires = time.time() + int(data.get("expires_in", 3600))
        return self._token

    def get(self, path: str, namespace: str, retries: int = 3, game: str = "forever") -> dict:
        """GET a path; namespace is e.g. 'dynamic' or 'static' (expanded to '<ns>-<game>-<region>')."""
        return self.get_with_headers(path, namespace, retries, game)[0]

    def get_with_headers(self, path: str, namespace: str, retries: int = 3,
                         game: str = "forever") -> tuple[dict, dict]:
        query = urllib.parse.urlencode({"locale": self.locale})
        req = urllib.request.Request(
            f"{self.base}{path}?{query}",
            headers={"Authorization": f"Bearer {self.token()}",
                     "Battlenet-Namespace": f"{namespace}-{game}-{self.region}",
                     "Accept-Encoding": "identity"},
        )
        for attempt in range(retries):
            try:
                return self._send(req)
            except ApiError as err:
                if attempt == retries - 1 or "HTTP 404" in str(err):
                    raise
                time.sleep(2 ** attempt)
        raise AssertionError("unreachable")

    def _send_json(self, req: urllib.request.Request) -> dict:
        return self._send(req)[0]

    @staticmethod
    def _send(req: urllib.request.Request) -> tuple[dict, dict]:
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.load(resp), dict(resp.headers)
        except urllib.error.HTTPError as err:
            try:
                body = err.read()[:200]
            except Exception:  # noqa: BLE001 - the error body can itself be cut off
                body = b""
            raise ApiError(f"HTTP {err.code} for {req.full_url}: {body!r}") from err
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as err:
            # Dropped connections and cut-off replies are retried like server errors.
            raise ApiError(f"network error for {req.full_url}: {err!r}"[:300]) from err

    # --- WoW: Forever endpoints -------------------------------------------------------

    def auction_house(self, house_id: int, ruleset_id: int = 1) -> list[dict]:
        """All listings of one auction house: items and commodities, normalised.

        The ruleset in the path must exist but does not filter: every EU ruleset lists the same houses.
        """
        return self.auction_house_snapshot(house_id, ruleset_id)[0]

    def auction_house_snapshot(self, house_id: int, ruleset_id: int = 1) -> tuple[list[dict], datetime]:
        """Listings plus the time Blizzard last updated them (from the Last-Modified header)."""
        base = f"/data/wow/ruleset/{ruleset_id}/auctions/{house_id}"
        items, headers = self.get_with_headers(base, "dynamic")
        commodities = self.get(base + "/commodities", "dynamic").get("auctions", [])
        modified = headers.get("Last-Modified") or headers.get("last-modified")
        when = parsedate_to_datetime(modified) if modified else datetime.now(timezone.utc)
        return normalise(items.get("auctions", []), commodities), when

    def item(self, item_id: int) -> dict:
        """Item data; some old items are missing from the Forever namespace, so fall back to Classic's."""
        try:
            return self.get(f"/data/wow/item/{item_id}", "static")
        except ApiError as err:
            if "HTTP 404" not in str(err):
                raise
            return self.get(f"/data/wow/item/{item_id}", "static", game="classic")


def item_key(item: dict) -> str:
    """Listing key: item ID, plus bonus lists (random suffixes etc.) when present."""
    bonus = item.get("bonus_lists")
    return f"{item['id']}:{','.join(map(str, sorted(bonus)))}" if bonus else str(item["id"])


def normalise(items: list[dict], commodities: list[dict]) -> list[dict]:
    """Turn raw listings into {id, key, item_id, unit_price, quantity, time_left}; drop bid-only listings."""
    out = []
    for a in items:
        if not a.get("buyout"):
            continue
        qty = a.get("quantity", 1) or 1
        out.append({"id": a.get("id"), "key": item_key(a["item"]), "item_id": a["item"]["id"],
                    "unit_price": a["buyout"] // qty, "quantity": qty, "time_left": a.get("time_left")})
    for a in commodities:
        out.append({"id": a.get("id"), "key": item_key(a["item"]), "item_id": a["item"]["id"],
                    "unit_price": a["unit_price"], "quantity": a["quantity"], "time_left": a.get("time_left")})
    return out
