#!/bin/sh
# Writes what depends on the machine, then becomes Asterisk.
set -eu
: "${OFFICEIT_PBX_PASSWORD:?is not set}"
umask 077

cat > /run/officeit/transport.conf <<EOF
[transport]
type = transport
protocol = udp
bind = ${OFFICEIT_SIP_HOST:-127.0.0.1}:${OFFICEIT_SIP_PORT:-5060}
EOF

cat > /run/officeit/ari.conf <<EOF
[officeit]
type = user
password = ${OFFICEIT_PBX_PASSWORD}
EOF

exec asterisk -f
