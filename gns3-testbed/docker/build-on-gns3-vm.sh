#!/bin/sh
# Builds the "srv-app" test image INSIDE the GNS3 VM (that's where GNS3 runs Docker).
#
#   1. Copy this file to the VM (password: gns3):
#        scp build-on-gns3-vm.sh gns3@<GNS3-VM-IP>:
#   2. Log in and run it:
#        ssh gns3@<GNS3-VM-IP>      (if a blue menu appears, choose "Shell")
#        sh build-on-gns3-vm.sh
#
# Result: a local image called lab/flaky-http:1 you can use as a GNS3 Docker template.
#
# The app listens on port 8080. You change how it behaves by visiting URLs:
#   /set/ok        -> 200 OK            (healthy)
#   /set/slow      -> 200 after 2 s     (HTTP "response time above limit" = Warning)
#   /set/error     -> 500               (Critical)
#   /set/notfound  -> 404               (Critical)
set -e
mkdir -p ~/flaky-http && cd ~/flaky-http

cat > app.py <<'EOF'
import os, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

SLOW_SECONDS = float(os.environ.get("SLOW_SECONDS", "2"))
CODES = {"ok": 200, "slow": 200, "error": 500, "notfound": 404}
state = {"mode": "ok"}

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, text):
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/set/"):
            mode = self.path[len("/set/"):].strip("/")
            if mode in CODES:
                state["mode"] = mode
                return self._send(200, "mode=%s\n" % mode)
            return self._send(400, "valid modes: %s\n" % " ".join(CODES))
        mode = state["mode"]
        if mode == "slow":
            time.sleep(SLOW_SECONDS)
        self._send(CODES[mode], "srv-app mode=%s\n" % mode)

    def log_message(self, fmt, *args):
        print("%s %s" % (self.client_address[0], fmt % args), flush=True)

print("flaky-http listening on :8080", flush=True)
ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
EOF

cat > Dockerfile <<'EOF'
FROM python:3.12-alpine
COPY app.py /app.py
EXPOSE 8080
CMD ["python", "-u", "/app.py"]
EOF

docker build -t lab/flaky-http:1 .
echo
echo "Done. In GNS3: New template -> Docker container -> existing image -> lab/flaky-http:1"
