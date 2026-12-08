// Build step (Dockerfile): give the pinned relay a second MQTT listener, TLS only, on MQTT_TLS_PORT, using the camera
// stream's certificate (data/stream-tls, which the robot pins). Same connection handler as the plain one, so the
// relay sees the robot's real address. No cert files -> it logs why and serves plain MQTT only. Fails the build if
// upstream's code moved (a newer pin must be checked, not silently left without TLS).
// AI-drafted (Claude Opus 5.5); human review pending.
'use strict';
const fs = require('fs');
const file = process.argv[2] || 'app.js';
const src = fs.readFileSync(file, 'utf8');
const anchor = '        this.mqttServer.listen(this.mqttPort, () => {';
if (src.includes('add-tls-listener.js:') || src.split(anchor).length !== 2 || !src.includes('new MQTTConnection(socket, connectionId, this);')) {
  console.error('add-tls-listener: upstream app.js changed (or already patched); check the pin');
  process.exit(1);
}
const added = `        // add-tls-listener.js: MQTT over TLS (voice control), certificate pinned by the robot
        if (process.env.MQTT_TLS_PORT) {
            const tlsDir = process.env.MQTT_TLS_DIR || '/app/tls';
            let creds = null;
            try {
                creds = { cert: fs.readFileSync(tlsDir + '/cert.pem'), key: fs.readFileSync(tlsDir + '/key.pem') };
            } catch (e) {
                console.warn('MQTT TLS off: no certificate in ' + tlsDir + ' (run stream-tls.sh)');
            }
            if (creds) {
                this.mqttTlsServer = require('tls').createServer({ ...creds, minVersion: 'TLSv1.2' }, (socket) => {
                    const connectionId = this.generateNewConnectionId();
                    debug(\`TLS client: \${connectionId}\`);
                    new MQTTConnection(socket, connectionId, this);
                });
                this.mqttTlsServer.on('tlsClientError', (err) => debug('TLS handshake failed: ' + err.message));
                this.mqttTlsServer.listen(Number(process.env.MQTT_TLS_PORT), () => {
                    console.warn('MQTT over TLS listening on port ' + process.env.MQTT_TLS_PORT);
                });
            }
        }
`;
let out = src.replace(anchor, added + anchor);
if (!/^const fs = require\('fs'\)/m.test(out)) out = "const fs = require('fs');\n" + out;
fs.writeFileSync(file, out);
console.log('add-tls-listener: added');
