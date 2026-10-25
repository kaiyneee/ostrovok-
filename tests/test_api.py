import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.contracts import Completion
from app.config import Settings
from app.main import create_app


class TravelModelFixture:
    """Deterministic provider double: integration coverage, not an NLP evaluation."""
    def __init__(self):
        self.requests = 0

    async def complete(self, messages, tools):
        import json
        self.requests += 1
        last = messages[-1]
        if last["role"] == "user":
            name = "update_brief"
            args = {"origin": "Москва", "destinations": ["Казань"], "adults": 2,
                    "date_from": (date.today() + timedelta(days=30)).isoformat(),
                    "nights": 3, "budget_total_rub": 200000}
        elif '"brief"' in last.get("content", ""):
            name, args = "search_trips", {"limit": 3}
        else:
            return Completion({"role": "assistant", "content": "Демонстрационные варианты готовы."}, {"cost": 0.0001}, "stop")
        return Completion({"role": "assistant", "content": None, "tool_calls": [{
            "id": str(self.requests), "type": "function", "function": {"name": name, "arguments": json.dumps(args)}
        }]}, {"cost": 0.0001}, "tool_calls")


class ApiFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp.name) / "sessions.sqlite3")
        self.model = TravelModelFixture()
        self.client = TestClient(create_app(database_path=self.database, client=self.model))

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def test_full_tool_flow_checkout_and_restart(self):
        state = self.client.get("/api/state").json()
        sid = state["session_id"]
        self.assertEqual(self.model.requests, 0)
        response = self.client.post("/api/chat", json={"session_id": sid, "message": "Спланируй поездку"})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual([event["name"] for event in data["tool_events"]], ["update_brief", "search_trips"])
        self.assertTrue(data["state"]["options"])
        self.assertNotIn("history", data["state"])
        option = data["state"]["options"][0]
        selected = self.client.post("/api/action", json={"session_id": sid, "action": "select", "args": {"option_id": option["id"]}})
        self.assertEqual(selected.status_code, 200)
        args = {"option_id": option["id"], "revision": data["state"]["revision"], "total_rub": 1}
        purchase = self.client.post("/api/action", json={"session_id": sid, "action": "confirm_booking", "args": args})
        self.assertEqual(purchase.status_code, 200, purchase.text)
        booking = purchase.json()["state"]["booking"]
        self.assertEqual(booking["total_rub"], option["total_rub"])
        repeated = self.client.post("/api/action", json={"session_id": sid, "action": "confirm_booking", "args": args}).json()
        self.assertEqual(len(repeated["state"]["bookings"]), 1)
        with TestClient(create_app(database_path=self.database, client=self.model)) as restarted:
            restored = restarted.get("/api/state", params={"session_id": sid}).json()
            self.assertEqual(restored["state"]["booking"]["reference"], booking["reference"])
            self.assertTrue(restored["messages"])
            metrics = restarted.get("/api/metrics", params={"session_id": sid}).json()
            self.assertEqual(metrics["demo_purchases"], 1)
            self.assertEqual(metrics["tool_calls"], 2)

    def test_no_model_is_explicit_and_parameters_survive(self):
        with TestClient(create_app(database_path=self.database, config=Settings(llm_api_key=""))) as client:
            state = client.get("/api/state").json()
            self.assertFalse(state["provider"]["configured"])
            response = client.post("/api/chat", json={"session_id": state["session_id"], "message": "Привет"})
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["error"], "model_not_configured")

    def test_input_validation_and_unknown_action(self):
        self.assertEqual(self.client.post("/api/chat", json={"message": "x" * 4001}).status_code, 422)
        self.assertEqual(self.client.get("/api/state?session_id=bad").status_code, 422)
        response = self.client.post("/api/action", json={"action": "charge_real_card", "args": {}})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "unknown_action")

    def test_returning_to_an_existing_purchase_does_not_inflate_metrics(self):
        data = self.client.post("/api/chat", json={"message": "Подбери поездку"}).json()
        sid, state = data["session_id"], data["state"]
        self.assertGreaterEqual(len(state["options"]), 2)
        first, second = state["options"][:2]
        for option in [first, second, first]:
            response = self.client.post("/api/action", json={"session_id": sid, "action": "confirm_booking",
                "args": {"option_id": option["id"], "revision": state["revision"]}})
            self.assertEqual(response.status_code, 200)
        metrics = self.client.get("/api/metrics", params={"session_id": sid}).json()
        self.assertEqual(metrics["demo_purchases"], 2)
        self.assertEqual(metrics["demo_gmv_rub"], first["total_rub"] + second["total_rub"])
