"""Tests for POST /api/voice with a mocked LLM, and for the HTTP client."""

import json
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import create_app
from app.llm import LLMBadResponse, LLMClient, LLMError, LLMTimeout

NOW = datetime(2026, 12, 3, 22, 49)


class FakeLLM:
    """Stands in for LLMClient: returns a canned answer and records the call."""

    def __init__(self, answer=None, exc=None):
        self.answer, self.exc, self.calls = answer, exc, []

    def complete_json(self, system, user, schema, schema_name="result"):
        self.calls.append({"system": system, "user": user, "schema": schema})
        if self.exc:
            raise self.exc
        # Like a strict JSON schema provider: every module key present.
        answer = {key: [] for key in schema["properties"]}
        answer["not_understood"] = None
        answer.update(self.answer or {})
        return answer


def food(**values):
    entry = {"ts": None, "meal": None, "description": None, "tags": [], "amount": None, "place": None, "symptoms": []}
    entry.update(values)
    return entry


def weight(**values):
    entry = {"ts": None, "kg": None, "bmi": None, "body_fat": None, "muscle": None, "bmr": None,
             "visceral_fat": None, "condition": None}
    entry.update(values)
    return entry


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BACKUPS_ENABLED", "0")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("VOICE_TOKEN", raising=False)
    app = create_app()
    app.config["CLOCK"] = lambda: NOW
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def use_llm(app, **kwargs):
    fake = FakeLLM(**kwargs)
    app.config["LLM_CLIENT"] = fake
    return fake


def all_entries(client):
    return client.get("/api/entries").get_json()["entries"]


# ------------------------------------------------------------ requested cases

def test_simple_sentence(app, client):
    fake = use_llm(app, answer={"food": [food(meal="Bebida", description="café", tags=["Café"])]})
    r = client.post("/api/voice", json={"text": "me acabo de tomar un café"})
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert body["message"] == "Anotado: café (Bebida) a las 22:49"
    entry = body["entries"][0]
    assert entry["module"] == "food" and entry["ts"] == "2026-12-03T22:49"
    # Defaults filled by the app, not by the LLM.
    assert entry["data"] == {"meal": "Bebida", "description": "café", "tags": ["Café"],
                             "amount": "Normal", "place": "Casa"}
    assert fake.calls[0]["user"] == "me acabo de tomar un café"
    assert "2026-12-03T22:49" in fake.calls[0]["system"]


def test_meal_default_by_hour_when_not_given(app, client):
    use_llm(app, answer={"food": [food(description="tostadas", ts="2026-12-03T08:30")]})
    entry = client.post("/api/voice", json={"text": "esta mañana tostadas"}).get_json()["entries"][0]
    assert entry["data"]["meal"] == "Desayuno"


def test_several_entries_from_one_sentence(app, client):
    use_llm(app, answer={
        "food": [food(meal="Cena", description="pasta", tags=["Gluten"], ts="2026-12-03T21:30")],
        "weight": [weight(kg=78.2)],
    })
    r = client.post("/api/voice", json={"text": "cené pasta y peso 78,2"})
    assert r.status_code == 201, r.get_json()
    body = r.get_json()
    assert [e["module"] for e in body["entries"]] == ["food", "weight"]
    assert body["entries"][1]["data"] == {"kg": 78.2, "condition": "En ayunas tras ir al baño"}
    assert body["message"] == "Anotado: pasta (Cena) a las 21:30; peso: 78,2 kg a las 22:49"


def test_invalid_entry_saves_nothing(app, client):
    use_llm(app, answer={"food": [food(description="pasta")], "weight": [weight(kg=782)]})
    r = client.post("/api/voice", json={"text": "cené pasta y peso 782"})
    assert r.status_code == 422
    body = r.get_json()
    assert body["error"] == "invalid"
    assert body["problems"][0]["fields"] == {"kg": "above_max"}
    assert "No se ha guardado nada" in body["message"] and "Peso" in body["message"]
    assert all_entries(client) == []


def test_daily_duplicate_saves_nothing(app, client):
    client.post("/api/entries", json={"module": "sleep", "ts": "2026-12-03", "data": {"hours": 7}})
    use_llm(app, answer={"sleep": [{"ts": None, "hours": 6.5}], "food": [food(description="café")]})
    r = client.post("/api/voice", json={"text": "anoche dormí 6 horas y media y me he tomado un café"})
    assert r.status_code == 409
    body = r.get_json()
    assert body["error"] == "exists" and body["date"] == "2026-12-03"
    assert "Sueño" in body["message"] and "hoy" in body["message"]
    assert len(all_entries(client)) == 1  # only the pre-existing sleep entry


def test_daily_duplicate_within_the_same_sentence(app, client):
    use_llm(app, answer={"sleep": [{"ts": None, "hours": 6}, {"ts": "2026-12-03", "hours": 7}]})
    r = client.post("/api/voice", json={"text": "dormí 6 horas, no, 7"})
    assert r.status_code == 409
    assert all_entries(client) == []


def test_llm_not_configured(app, client):
    app.config["LLM_CLIENT"] = None
    r = client.post("/api/voice", json={"text": "peso 78"})
    assert r.status_code == 503
    assert r.get_json()["error"] == "not_configured"
    assert "LLM_API_KEY" in r.get_json()["message"]
    # The rest of the app keeps working.
    assert client.post("/api/entries", json={"module": "weight", "ts": "2026-12-03T08:00",
                                              "data": {"kg": 78}}).status_code == 201


# ------------------------------------------------------------ other behaviour

def test_sleep_last_night_goes_to_today(app, client):
    fake = use_llm(app, answer={"sleep": [{"ts": None, "hours": 6.5}]})
    r = client.post("/api/voice", json={"text": "anoche dormí 6 horas y media"})
    assert r.status_code == 201
    assert r.get_json()["entries"][0]["ts"] == "2026-12-03"
    assert r.get_json()["message"] == "Anotado: sueño: 6,5 h (hoy)"
    assert "el día en que te levantas" in fake.calls[0]["system"]


def test_timestamps_are_normalized(app, client):
    use_llm(app, answer={
        "bowel": [{"ts": "2026-12-02 21:30:00+01:00", "bristol": 4, "urgency": None, "pain": None,
                   "incomplete": None, "observations": []}],
        "sleep": [{"ts": "2026-12-02T08:00", "hours": 7}],
    })
    body = client.post("/api/voice", json={"text": "..."}).get_json()
    assert [e["ts"] for e in body["entries"]] == ["2026-12-02T21:30", "2026-12-02"]
    assert body["message"] == ("Anotado: baño: tipo 4 (Lisa y blanda), ayer a las 21:30; "
                               "sueño: 7 h (ayer)")


def test_not_understood(app, client):
    use_llm(app, answer={"not_understood": "la frase no habla de comida, baño, peso ni sueño."})
    r = client.post("/api/voice", json={"text": "qué tiempo hace mañana"})
    assert r.status_code == 422 and r.get_json()["error"] == "not_understood"
    assert "no habla de comida" in r.get_json()["message"]
    use_llm(app, answer={})
    assert client.post("/api/voice", json={"text": "eh"}).status_code == 422


@pytest.mark.parametrize("exc, status, code", [
    (LLMTimeout("timeout"), 504, "llm_timeout"),
    (LLMBadResponse("not_json"), 502, "llm_bad_response"),
    (LLMError("unreachable"), 502, "llm_error"),
])
def test_llm_failures(app, client, exc, status, code):
    use_llm(app, exc=exc)
    r = client.post("/api/voice", json={"text": "peso 78"})
    assert r.status_code == status and r.get_json()["error"] == code
    assert all_entries(client) == []


def test_malformed_llm_answer(app, client):
    use_llm(app, answer={"food": "café"})
    assert client.post("/api/voice", json={"text": "café"}).status_code == 502


def test_text_validation(app, client):
    use_llm(app)
    assert client.post("/api/voice", json={"text": "  "}).status_code == 400
    assert client.post("/api/voice", json={}).status_code == 400
    assert client.post("/api/voice", json={"text": "x" * 1001}).status_code == 400
    r = client.post("/api/voice", data="peso 78", content_type="text/plain")
    assert r.status_code == 422  # plain text accepted; the fake LLM returns nothing


def test_voice_token(app, client):
    use_llm(app, answer={"weight": [weight(kg=78)]})
    app.config["VOICE_TOKEN"] = "s3cret"
    assert client.post("/api/voice", json={"text": "peso 78"}).status_code == 401
    assert client.post("/api/voice", json={"text": "peso 78"}, headers={"X-Voice-Token": "nope"}).status_code == 401
    assert client.post("/api/voice", json={"text": "peso 78"}, headers={"X-Voice-Token": "s3cret"}).status_code == 201
    assert client.post("/api/voice", json={"text": "peso 78"},
                       headers={"Authorization": "Bearer s3cret"}).status_code == 201


def test_schema_follows_enabled_modules_and_db_options(app, client):
    client.post("/api/options", json={"module": "food", "field": "tags", "value": "FODMAP"})
    client.put("/api/settings/modules/journal", json={"enabled": False})
    fake = use_llm(app, answer={"not_understood": "nada"})
    client.post("/api/voice", json={"text": "hola"})
    schema = fake.calls[0]["schema"]
    assert set(schema["properties"]) == {"food", "bowel", "weight", "sleep", "not_understood"}
    assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
    food_item = schema["properties"]["food"]["items"]
    assert "FODMAP" in food_item["properties"]["tags"]["items"]["enum"]
    assert food_item["properties"]["meal"]["enum"][-1] is None
    assert set(food_item["required"]) == set(food_item["properties"])
    assert "journal" not in fake.calls[0]["system"]


def test_env_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BACKUPS_ENABLED", "0")
    monkeypatch.setenv("LLM_API_KEY", "")
    assert create_app().config["LLM_CLIENT"] is None
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_TIMEOUT", "300")
    llm = create_app().config["LLM_CLIENT"]
    assert llm.base_url == "https://api.eu.mistral.ai/v1" and llm.model == "mistral-small-latest"
    assert llm.timeout == 25  # capped below gunicorn's 30 s


# ------------------------------------------------------------ HTTP client against a fake server

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        self.server.requests.append({"path": self.path, "headers": dict(self.headers),
                                     "body": json.loads(self.rfile.read(length))})
        status, body, delay = self.server.reply
        time.sleep(delay)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    srv.requests = []
    srv.reply = (200, {}, 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()


def completion(content):
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


def test_client_sends_openai_compatible_request(server):
    server.reply = (200, completion('{"weight": []}'), 0)
    llm = LLMClient(f"http://127.0.0.1:{server.server_port}/v1/", "key-123", "mistral-small-latest", 5)
    assert llm.complete_json("sys", "peso 78", {"type": "object"}, "entries") == {"weight": []}
    req = server.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["headers"]["Authorization"] == "Bearer key-123"
    assert req["body"]["model"] == "mistral-small-latest"
    assert req["body"]["messages"][1] == {"role": "user", "content": "peso 78"}
    assert req["body"]["response_format"] == {
        "type": "json_schema", "json_schema": {"name": "entries", "schema": {"type": "object"}, "strict": True}}


def test_client_errors(server):
    llm = LLMClient(f"http://127.0.0.1:{server.server_port}/v1", "k", "m", 1)
    server.reply = (200, completion("```json\n{\"a\": 1}\n```"), 0)
    assert llm.complete_json("s", "u", {}) == {"a": 1}
    server.reply = (200, completion("Claro, aquí tienes: café"), 0)
    with pytest.raises(LLMBadResponse):
        llm.complete_json("s", "u", {})
    server.reply = (401, {"message": "Unauthorized"}, 0)
    with pytest.raises(LLMError):
        llm.complete_json("s", "u", {})
    server.reply = (200, completion("{}"), 1.5)
    with pytest.raises(LLMTimeout):
        llm.complete_json("s", "u", {})
    unreachable = LLMClient("http://127.0.0.1:9/v1", "k", "m", 2)
    with pytest.raises(LLMError):
        unreachable.complete_json("s", "u", {})
