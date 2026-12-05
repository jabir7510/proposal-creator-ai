from httpx import AsyncClient

from app.core.permissions import Role
from tests.integration.conftest import MakeMember, MakeWorkspace, login

ANSWERS = [
    "Desert Re Brokers",
    "Huda Saleh",
    "huda@desertre.example",
    "desertre.example",
    "skip",
    "UAE",
    "We need to digitise policy issuance and renewal reminders.",
]


async def _chat(client: AsyncClient, consent: str) -> tuple[str, list[dict[str, object]]]:
    start = (await client.post("/api/v1/chat/sessions")).json()
    sid, token = start["session_id"], start["session_token"]
    replies = []
    for message in [*ANSWERS, consent]:
        r = await client.post(
            f"/api/v1/chat/sessions/{sid}/messages",
            json={"message": message},
            headers={"X-Chat-Token": token},
        )
        replies.append(r.json())
    return sid, replies


async def test_chat_creates_lead_with_consent(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    ws = await make_workspace(slug="intake-ws")
    _, replies = await _chat(client, "yes")
    assert replies[-1]["status"] == "completed"
    headers = await login(client, await make_member(ws, Role.STAFF))
    leads = (await client.get("/api/v1/prospects", headers=headers)).json()["items"]
    assert [(p["company_name"], p["lead_source"], p["industry"]) for p in leads] == [
        ("Desert Re Brokers", "chatbot", None)
    ]


async def test_chat_declined_keeps_nothing(
    client: AsyncClient, make_workspace: MakeWorkspace, make_member: MakeMember
) -> None:
    ws = await make_workspace(slug="intake-ws")
    _, replies = await _chat(client, "no")
    assert replies[-1]["status"] == "declined"
    headers = await login(client, await make_member(ws, Role.STAFF))
    assert (await client.get("/api/v1/prospects", headers=headers)).json()["items"] == []


async def test_chat_validation_and_token(
    client: AsyncClient, make_workspace: MakeWorkspace
) -> None:
    await make_workspace(slug="intake-ws")
    start = (await client.post("/api/v1/chat/sessions")).json()
    url = f"/api/v1/chat/sessions/{start['session_id']}/messages"
    wrong = await client.post(url, json={"message": "Acme"}, headers={"X-Chat-Token": "guess"})
    assert wrong.status_code == 404
    ok = {"X-Chat-Token": start["session_token"]}
    await client.post(url, json={"message": "Acme"}, headers=ok)
    await client.post(url, json={"message": "Bob Jones"}, headers=ok)
    bad_email = (await client.post(url, json={"message": "not-an-email"}, headers=ok)).json()
    assert bad_email["error"] and "email" in bad_email["question"].lower()
