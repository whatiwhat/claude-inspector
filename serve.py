#!/usr/bin/env python3
"""SSE-capable dev server for Claude Inspector.

Serves static files (viewer.html, tasks/) and adds a streaming endpoint:
  GET /stream?file=tasks/foo.jsonl

The SSE endpoint sends all existing lines, then polls for new lines every 500ms.
"""

import os
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = 7676
POLL_INTERVAL = 0.5  # seconds


class StreamHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/stream":
            self.handle_sse(parsed)
        else:
            super().do_GET()

    def handle_sse(self, parsed):
        params = parse_qs(parsed.query)
        file_param = params.get("file", [None])[0]
        if not file_param:
            self.send_error(400, "Missing ?file= parameter")
            return

        # Resolve relative to cwd (the inspector directory)
        file_path = os.path.abspath(file_param)
        # Safety: only allow files under cwd
        cwd = os.path.abspath(".")
        if not file_path.startswith(cwd + os.sep) and file_path != cwd:
            self.send_error(403, "Path not allowed")
            return
        if not os.path.isfile(file_path):
            self.send_error(404, "File not found")
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        try:
            with open(file_path, "r") as f:
                # Send all existing lines
                count = 0
                for line in f:
                    line = line.strip()
                    if line:
                        self.wfile.write(f"data: {line}\n\n".encode())
                        self.wfile.flush()
                        count += 1

                # Signal that initial batch is done
                self.wfile.write(f"event: init\ndata: {count}\n\n".encode())
                self.wfile.flush()

                # Poll for new data
                while True:
                    time.sleep(POLL_INTERVAL)
                    line = f.readline()
                    if line:
                        line = line.strip()
                        if line:
                            self.wfile.write(f"data: {line}\n\n".encode())
                            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            # Client disconnected
            pass

    def log_message(self, format, *args):
        # Suppress noisy SSE polling logs, keep others
        if args and "/stream?" in str(args[0]):
            return
        super().log_message(format, *args)


def main():
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    server = ThreadingHTTPServer(("", PORT), StreamHandler)
    print(f"Inspector server running at http://localhost:{PORT}/viewer.html")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
        server.shutdown()


if __name__ == "__main__":
    main()
