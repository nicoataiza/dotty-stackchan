#!/usr/bin/env bash
# The Pi's own certificate for the robot's encrypted camera upload (vision_sink.py, port 8443).
# The robot trusts exactly this certificate (it is pinned in her NVS by deploy/robot/provision_stream_tls.py), so no
# outside certificate authority is involved and nobody else on the network can pose as the Pi.
#
#   bash deploy/pi/stream-tls.sh [DIR]      # default: deploy/pi/data/stream-tls
#
# Makes cert.pem + key.pem (EC P-256, self-signed, valid until 2125) once; an existing pair is kept, because a new
# certificate means provisioning the robot again. key.pem is mode 600 and never leaves the Pi.
# AI-drafted (Claude Opus 5.5); human review pending.
set -euo pipefail
dir="${1:-$(cd "$(dirname "$0")" && pwd)/data/stream-tls}"
mkdir -p "$dir"
chmod 700 "$dir"
if [[ -s "$dir/cert.pem" && -s "$dir/key.pem" ]]; then
  echo "kept the existing certificate in $dir"
else
  umask 077
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -sha256 -days 36500 \
    -subj "/CN=stackchan-pi camera stream" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,digitalSignature,keyCertSign" \
    -keyout "$dir/key.pem" -out "$dir/cert.pem" 2>/dev/null
  chmod 600 "$dir/key.pem"
  chmod 644 "$dir/cert.pem"
  echo "made a new certificate in $dir (provision the robot with it: deploy/robot/provision_stream_tls.py)"
fi
openssl x509 -in "$dir/cert.pem" -noout -fingerprint -sha256
