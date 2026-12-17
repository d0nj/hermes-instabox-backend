"""Hermes configuration extensions to the official InstaBox SDK."""

import uuid

import httpx
from instabox import Client, InstaboxError, NotFoundError


class GuestClient(httpx.Client):
    """SDK 0.5.19 has no guest_user keyword. Only extend machine creation."""

    def __init__(self, user: str, timeout: float):
        super().__init__(timeout=timeout)
        self.user = user

    def build_request(self, method, url, **kwargs):
        if method == "POST" and httpx.URL(url).path.endswith("/v1/machines"):
            kwargs["json"] = {**kwargs["json"], "guestUser": self.user}
        return super().build_request(method, url, **kwargs)


class InstaboxClient(Client):
    def usage_cost(self):
        # The Python SDK lacks a workspace usage method in 0.5.19.
        return self._request("GET", "/v1/usage")["cost"]

    def issue_certificate(self, machine_id, public_key):
        # SDK 0.5.19 does not yet expose the connections endpoint.
        from urllib.parse import quote
        return self._request("POST", f"/v1/machines/{quote(machine_id, safe='')}/connections",
                             idempotency_key=uuid.uuid4().hex,
                             json={"publicKey": public_key.strip(), "ttlSeconds": 600})

    def __init__(self, api_key, *, base_url, timeout=60, guest_user=None):
        self.guest_http = GuestClient(guest_user, timeout) if guest_user else None
        super().__init__(api_key, base_url=base_url, timeout=timeout, http_client=self.guest_http)

    def close(self):
        super().close()
        if self.guest_http:
            self.guest_http.close()

    def get_machine(self, ref):
        try:
            return self.machines.get(ref)
        except NotFoundError:
            return None

    def resolve_snapshot(self, ref):
        try:
            snapshot = self.snapshots.get(ref)
        except NotFoundError:
            available = self.snapshots.list()
            matches = [s for s in available if s.name == ref]
            if not matches:
                names = ", ".join(sorted(s.name for s in available))
                hint = f"Available snapshots: {names}." if names else "You have no snapshots yet (instabox snapshot ls)."
                raise InstaboxError(f"InstaBox snapshot {ref!r} not found. {hint}") from None
            if len(matches) != 1:
                raise InstaboxError(f"Multiple snapshots named {ref!r}. Use a snapshot ID.") from None
            snapshot = matches[0]
        if snapshot.status != "ready":
            raise InstaboxError(f"InstaBox snapshot {ref} is {snapshot.status}. Select a ready snapshot.")
        return snapshot
