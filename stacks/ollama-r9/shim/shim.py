#!/usr/bin/env python3
"""Thinking-off shim for Ollama (stdlib only).

openGym's Coach talks to Ollama through the OpenAI-style /v1/chat/completions endpoint, and
that connection has no setting to turn off a reasoning model's "thinking". gemma4 thinks by
default; the thinking eats the whole reply budget and the answer is cut off (22-job test: ~4
passed with thinking, 22 without). This shim sits in front of Ollama and adds
"reasoning_effort": "none" to each chat request that does not already say otherwise. Everything
else (other paths, models, streaming) is passed through unchanged.
"""
import json, os, sys, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.environ.get("UPSTREAM", "http://ollama:11434").rstrip("/")
PORT = int(os.environ.get("PORT", "11435"))
TIMEOUT = int(os.environ.get("UPSTREAM_TIMEOUT", "900"))


class Shim(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # response ends when the connection closes: simplest way to stream

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _proxy(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        if body and self.command == "POST" and self.path.split("?")[0] == "/v1/chat/completions":
            try:
                data = json.loads(body)
                if isinstance(data, dict) and "reasoning_effort" not in data:
                    data["reasoning_effort"] = "none"
                    body = json.dumps(data).encode()
            except ValueError:
                pass  # not JSON: forward untouched and let Ollama complain
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() in ("content-type", "authorization", "accept")}
        if body is not None:
            headers["Content-Length"] = str(len(body))
        req = urllib.request.Request(UPSTREAM + self.path, data=body, headers=headers, method=self.command)
        try:
            resp = urllib.request.urlopen(req, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            resp = e
        except Exception as e:  # upstream down
            msg = json.dumps({"error": {"message": "shim: upstream unreachable: %s" % e}}).encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(msg)
            return
        self.send_response(resp.status if hasattr(resp, "status") else resp.code)
        for k, v in resp.headers.items():
            if k.lower() in ("content-type", "cache-control"):
                self.send_header(k, v)
        self.end_headers()
        try:
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _proxy


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Shim).serve_forever()
