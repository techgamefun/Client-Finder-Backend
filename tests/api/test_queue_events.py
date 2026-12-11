import asyncio
import json
from types import SimpleNamespace

from app.api import queue_events


def test_queue_websocket_forwards_database_events(client, monkeypatch):
    organization_id = client.get("/api/v1/auth/me").json()["organization_id"]

    class FakeConnection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, _exc_type, _exc, _traceback):
            return False

        async def execute(self, query):
            assert query == "LISTEN queue_job_events"

        async def notifies(self):
            yield SimpleNamespace(
                payload=json.dumps(
                    {
                        "kind": "crawler",
                        "id": "job-id",
                        "status": "running",
                        "organization_id": organization_id,
                    }
                )
            )
            await asyncio.Event().wait()

    async def fake_connect():
        return FakeConnection()

    monkeypatch.setattr(
        queue_events,
        "_connect_to_queue_events",
        fake_connect,
    )

    with client.websocket_connect("/api/v1/queue/events") as websocket:
        assert websocket.receive_json() == {
            "kind": "crawler",
            "id": "job-id",
            "status": "running",
        }


def test_non_admin_queue_listener_only_forwards_campaign_events():
    organization_id = "organization-id"

    class FakeConnection:
        async def notifies(self):
            for kind in ("crawler", "email_campaign_recipient"):
                yield SimpleNamespace(
                    payload=json.dumps(
                        {
                            "kind": kind,
                            "id": "event-id",
                            "organization_id": organization_id,
                        }
                    )
                )

    class FakeWebSocket:
        sent: list[str] = []

        async def send_text(self, message):
            self.sent.append(message)

    async def run():
        websocket = FakeWebSocket()
        await queue_events._forward_notifications(
            websocket,
            FakeConnection(),
            organization_id,
            is_platform_admin=False,
        )
        return websocket.sent

    assert [json.loads(event)["kind"] for event in asyncio.run(run())] == [
        "email_campaign_recipient",
    ]
