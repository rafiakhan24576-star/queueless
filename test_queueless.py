import os, tempfile
os.environ["QUEUELESS_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")

from fastapi.testclient import TestClient
from main import app

client = TestClient(app)


def setup_queue(counters=1):
    q = client.post("/queues", json={"name": "Bank", "prefix": "b", "default_service_minutes": 5}).json()
    cs = [client.post(f"/queues/{q['id']}/counters", json={"name": f"C{i}"}).json() for i in range(counters)]
    return q, cs


def test_unique_tokens():
    q, _ = setup_queue()
    codes = [client.post(f"/queues/{q['id']}/tokens", json={"customer_name": n}).json()["token_code"] for n in "abc"]
    assert codes == ["B-001", "B-002", "B-003"]


def test_wait_time_and_position():
    q, _ = setup_queue()
    for n in "abc":
        t = client.post(f"/queues/{q['id']}/tokens", json={"customer_name": n}).json()
    assert t["position"] == 3 and t["people_ahead"] == 2
    assert t["estimated_wait_minutes"] == 10.0  # 2 ahead x 5 min / 1 counter


def test_more_counters_means_shorter_wait():
    q, cs = setup_queue(counters=2)
    for n in "abc":
        t = client.post(f"/queues/{q['id']}/tokens", json={"customer_name": n}).json()
    assert t["estimated_wait_minutes"] == 5.0  # 2 x 5 / 2 counters
    client.patch(f"/counters/{cs[1]['id']}", json={"status": "closed"})
    assert client.get(f"/tokens/{t['id']}").json()["estimated_wait_minutes"] == 10.0


def test_call_next_serve_and_no_double_processing():
    q, cs = setup_queue()
    t = client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "a"}).json()
    called = client.post(f"/counters/{cs[0]['id']}/call-next").json()
    assert called["id"] == t["id"] and called["status"] == "serving"
    assert client.post(f"/tokens/{t['id']}/serve").json()["status"] == "served"
    assert client.post(f"/tokens/{t['id']}/serve").status_code == 409  # already served
    assert client.post(f"/tokens/{t['id']}/skip").status_code == 409


def test_emergency_goes_first():
    q, cs = setup_queue()
    client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "normal"})
    e = client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "urgent", "priority": 1}).json()
    assert client.post(f"/counters/{cs[0]['id']}/call-next").json()["id"] == e["id"]


def test_cancel_updates_positions():
    q, _ = setup_queue()
    a = client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "a"}).json()
    b = client.post(f"/queues/{q['id']}/tokens", json={"customer_name": "b"}).json()
    assert b["position"] == 2
    client.post(f"/tokens/{a['id']}/cancel")
    assert client.get(f"/tokens/{b['id']}").json()["position"] == 1
