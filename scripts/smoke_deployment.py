"""HTTP deployment smoke without an LLM key; run before/after recreating app."""

import argparse
import json
from pathlib import Path
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["prepare", "verify"])
    parser.add_argument("--url", default="http://127.0.0.1")
    parser.add_argument("--record", type=Path, required=True)
    args = parser.parse_args()

    def request(path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = Request(args.url.rstrip("/") + path, data=data,
                      headers={"Content-Type": "application/json"} if data else {})
        with urlopen(req, timeout=10) as response:
            return json.load(response)

    assert request("/health")["status"] == "ok"
    if args.mode == "prepare":
        result = request("/api/action", {"action": "reset_trip"})
        record = {"session_id": result["session_id"], "revision": result["state"]["revision"]}
        assert record["revision"] > 0  # A newly-created, lost session would have revision 0.
        args.record.write_text(json.dumps(record))
    else:
        record = json.loads(args.record.read_text())
        restored = request("/api/state?session_id=" + record["session_id"])
        assert restored["state"]["revision"] == record["revision"], "State lost after container recreation"
    print("Deployment smoke:", args.mode, "OK")


if __name__ == "__main__":
    main()
