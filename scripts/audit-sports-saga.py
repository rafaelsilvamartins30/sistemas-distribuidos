"""Exercise paid team and free-agent enrollment through the local Gateway."""

import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

BASE = os.environ.get("UNIR_DEMO_BASE_URL", "http://localhost:18180")
WEB = "/api/v1/web"
ADMIN = "/api/v1/admin"


def request(path, token=None, data=None, method=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode()
    with urlopen(
        Request(BASE + path, data=body, headers=headers, method=method), timeout=12
    ) as response:
        content = response.read()
        return json.loads(content) if content else None


def authenticate(account):
    data = urlencode(
        {
            "grant_type": "password",
            "client_id": "unir-web",
            "username": account["email"],
            "password": account["password"],
        }
    ).encode()
    with urlopen(
        BASE + "/realms/unir/protocol/openid-connect/token", data, timeout=12
    ) as response:
        return json.load(response)["access_token"]


def wait_for(probe, description):
    for _ in range(60):
        result = probe()
        if result:
            return result
        time.sleep(0.5)
    raise AssertionError(f"Timed out waiting for {description}")


def main():
    assert urlsplit(BASE).hostname in {"localhost", "127.0.0.1"}
    accounts = json.loads(Path("config/local-demo-accounts.json").read_text())[
        "accounts"
    ]
    admin, captain, partner, athlete = map(
        authenticate,
        (accounts[alias] for alias in ("admin", "aluno1", "aluno2", "aluno3")),
    )
    organizer = next(
        item
        for item in request(WEB + "/events/organizer-contexts", admin)["items"]
        if item["organizerType"] == "UNIVERSITY"
    )
    sports = request(WEB + "/sports?page=0&size=100", admin)
    sport = next(
        item for item in sports["items"] if item["name"] == "Tênis de mesa em duplas"
    )
    season = request(
        ADMIN + "/seasons",
        admin,
        {
            "title": f"Auditoria Saga esportiva {uuid.uuid4().hex[:8]}",
            "sportId": sport["id"],
            "skillLevel": "RECREATIONAL",
            "organizerType": organizer["organizerType"],
            "organizerId": organizer["organizerId"],
            "rosterMin": 2,
            "rosterMax": 2,
            "teamEntryPrice": 2500,
            "freeAgentPrice": 1000,
            "registrationDeadline": (
                datetime.now(timezone.utc) + timedelta(days=1)
            ).isoformat(),
        },
    )
    context = f"/sports-events/SEASON/{season['id']}"
    print("Season:", season["id"], flush=True)

    def charges(token):
        return request(WEB + "/payments/me", token)["items"]

    def charge(token, reference, status):
        return next(
            (
                c
                for c in charges(token)
                if c["referenceId"] == reference and c["status"] == status
            ),
            None,
        )

    def overview(token):
        return request(WEB + context + "/overview", token)

    def confirmed_team(team_id):
        return next(
            (
                t
                for t in overview(captain)["teams"]
                if t["id"] == team_id and t["status"] == "CONFIRMED"
            ),
            None,
        )

    team = request(
        WEB + context + "/teams",
        captain,
        {"name": "Equipe de auditoria", "reservedPlayerCount": 2},
    )
    team_id = team["id"]
    assert team["status"] == "PENDING_PAYMENT", team
    wait_for(lambda: charge(captain, team_id, "PENDING"), "team charge")
    request(WEB + f"/payments/{team_id}/confirm", captain, {})
    team = wait_for(lambda: confirmed_team(team_id), "team confirmation and invitation")
    invite_code = team["inviteCode"]
    assert invite_code and team["inviteActive"]
    partner_before = {c["referenceId"] for c in charges(partner)}
    request(WEB + context + "/teams/join", partner, {"inviteCode": invite_code})
    assert len(confirmed_team(team_id)["members"]) == 2
    assert {c["referenceId"] for c in charges(partner)} == partner_before
    print(
        "Team PENDING_PAYMENT -> CONFIRMED; partner joined, no partner charge:",
        team_id,
        flush=True,
    )

    prior = {c["referenceId"] for c in charges(athlete)}
    free = request(WEB + context + "/free-agents", athlete, {})
    assert free["status"] == "PENDING_PAYMENT", free
    pending = wait_for(
        lambda: next(
            (
                c
                for c in charges(athlete)
                if c["referenceId"] not in prior and c["status"] == "PENDING"
            ),
            None,
        ),
        "free-agent charge",
    )
    free_id = pending["referenceId"]
    request(WEB + f"/payments/{free_id}/confirm", athlete, {})

    def settled_athlete():
        view = overview(athlete)
        if view["viewerPendingPayment"]:
            return None
        if view["viewerTeamId"]:
            return "ALLOCATED"
        if view["viewerFreeAgentQueued"]:
            return "QUEUED"
        return None

    free_status = wait_for(settled_athlete, "free-agent allocation or waitlist")
    assert charge(athlete, free_id, "PAID")
    print(f"Free agent PAID and {free_status}:", free_id, flush=True)
    request(ADMIN + context + "/cancel", admin, {})
    assert overview(admin)["status"] == "CANCELLED"
    for payer, reference in ((captain, team_id), (athlete, free_id)):
        wait_for(
            partial(charge, payer, reference, "REFUNDED"), f"refund for {reference}"
        )
    print("Season CANCELLED; team and free-agent charges REFUNDED.", flush=True)


if __name__ == "__main__":
    main()
