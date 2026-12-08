# MQTT+UDP relay for the robot's voice audio (docs/standalone-pi.md, "Voice over UDP").
# Upstream: xinnan-tech/xiaozhi-mqtt-gateway (MIT), pinned to one commit and checked by sha256; npm installs exactly
# package-lock.json (generated from that commit's package.json). AI-drafted (Claude Opus 5.5); human review pending.
FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb

ARG GW_COMMIT=a6562e7cd31f962c4b0db05dabaaeedbf5566cd1
WORKDIR /app
ADD --checksum=sha256:9e6f9a91dce972745c810f484e14dc4b7fcb3c6ef77f7107fcf6ff886408dd2c \
    https://github.com/xinnan-tech/xiaozhi-mqtt-gateway/archive/${GW_COMMIT}.tar.gz /tmp/gw.tgz
RUN tar -xzf /tmp/gw.tgz --strip-components=1 -C /app && rm /tmp/gw.tgz
# Upstream logs one line per forwarded audio packet (~16 a second while she talks): make it a debug line. Fails the
# build if the line moved, so a newer pin is checked rather than silently noisy.
RUN grep -q 'console.log(`收到UDP音频数据' app.js && sed -i 's/console.log(`收到UDP音频数据/debug(`收到UDP音频数据/' app.js \
    && ! grep -q 'console.log(`收到UDP音频数据' app.js
COPY add-tls-listener.js /tmp/
RUN node /tmp/add-tls-listener.js app.js && rm /tmp/add-tls-listener.js
COPY package.json package-lock.json /app/
RUN npm ci --omit=dev --no-audit --no-fund && npm cache clean --force

USER node
# 1883/tcp MQTT (control), 8883/tcp MQTT over TLS (control; when MQTT_TLS_PORT is set), 1883/udp audio. The admin API (8007) is not published by compose.
CMD ["node", "app.js"]
