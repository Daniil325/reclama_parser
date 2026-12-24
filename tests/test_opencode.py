"""Opt-in OpenCode integration test with temporary settings and a loopback-only fake model."""

import base64
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from reclama_parser.config import PROJECT
from tests.fixtures import (
    ADVERTISER,
    CAMPAIGN,
    PNG,
    SCREENSHOT_PNG,
    import_card,
    write_reference_examples,
)


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(
            self.rfile.read(int(self.headers["Content-Length"]))
        )
        self.server.requests.append(request)
        function = "ads_ads_get_review_context"
        calls = {tool["function"]["name"] for tool in request.get("tools", [])}
        if function in calls and not any(
            m["role"] == "tool" for m in request["messages"]
        ):
            args = json.dumps({"review_id": self.server.review_id})
            delta = {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "test",
                        "type": "function",
                        "function": {"name": function, "arguments": args},
                    }
                ]
            }
            reason = "tool_calls"
        else:
            delta, reason = {"content": "ok"}, "stop"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for change, stop in [
            ({"role": "assistant"}, None),
            (delta, None),
            ({}, reason),
        ]:
            event = {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "test",
                "choices": [
                    {"index": 0, "delta": change, "finish_reason": stop}
                ],
            }
            self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


@unittest.skipUnless(
    os.environ.get("TEST_OPENCODE") == "1",
    "Requires local OpenCode 2 with loopback",
)
class Integration(unittest.TestCase):
    def test_images(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            ThreadingHTTPServer(("127.0.0.1", 0), Model) as model,
        ):
            root = Path(tmp)
            archive = root / "archive"
            references = root / "references"
            good, bad = write_reference_examples(references)
            orig = root / "original.png"
            orig.write_bytes(PNG)
            shot = root / "shot.png"
            shot.write_bytes(SCREENSHOT_PNG)
            model.review_id = import_card(
                archive, "https://news.test", ADVERTISER, CAMPAIGN, shot, orig
            )
            model.requests = []
            env = dict(
                os.environ,
                ADS_ARCHIVE=str(archive),
                ADS_REFERENCES=str(references),
                OPENCODE_DISABLE_AUTOUPDATE="1",
            )
            for key in ("CONFIG", "DATA", "CACHE", "STATE"):
                env[f"XDG_{key}_HOME"] = str(root / key)
            for key in (
                "OPENCODE_CONFIG",
                "OPENCODE_CONFIG_DIR",
                "OPENCODE_CONFIG_CONTENT",
            ):
                env.pop(key, None)
            config = root / "CONFIG/opencode"
            config.mkdir(parents=True)
            provider = {
                "name": "Test",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {
                    "baseURL": f"http://127.0.0.1:{model.server_port}/v1",
                    "apiKey": "dummy",
                },
                "models": {
                    "test": {
                        "name": "Test",
                        "modelID": "test",
                        "capabilities": {
                            "tools": True,
                            "input": ["text", "image"],
                            "output": ["text"],
                        },
                        "limit": {"context": 65536, "output": 2048},
                    }
                },
            }
            (config / "opencode.json").write_text(
                json.dumps(
                    {"model": "test/test", "providers": {"test": provider}}
                )
            )
            # Use this checkout's project configuration and agent without involving any personal session.
            threading.Thread(target=model.serve_forever, daemon=True).start()
            try:
                result = subprocess.run(
                    [
                        "opencode",
                        "run",
                        "--standalone",
                        "--model",
                        "test/test",
                        "--title",
                        "local mock",
                        "check",
                    ],
                    cwd=PROJECT,
                    env=env,
                    capture_output=True,
                    timeout=40,
                )
                self.assertEqual(result.returncode, 0, result.stderr[:500])
            finally:
                model.shutdown()
            request = next(
                r
                for r in model.requests
                if any(m["role"] == "tool" for m in r["messages"])
            )
            tools = {tool["function"]["name"] for tool in request["tools"]}
            self.assertIn("ads_ads_export_review", tools)
            self.assertNotIn("shell", tools)
            images = [
                base64.b64decode(c["image_url"]["url"].split(",", 1)[1])
                for m in request["messages"]
                if isinstance(m.get("content"), list)
                for c in m["content"]
                if c.get("type") == "image_url"
            ]
            self.assertEqual(len(images), 4)
            self.assertTrue(
                images
                == [PNG, shot.read_bytes(), good.read_bytes(), bad.read_bytes()]
            )
            self.assertIn("image_number", str(request["messages"]))
