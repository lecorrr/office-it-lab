ARG UBUNTU_IMAGE=ubuntu:24.04

FROM ${UBUNTU_IMAGE} AS sounds
RUN apt-get update \
    && apt-get install --yes --no-install-recommends python3-yaml rhvoice rhvoice-ukrainian sox
COPY pbx/make_sounds.py company/telephony.yaml /src/
RUN python3 /src/make_sounds.py /src/telephony.yaml /sounds

FROM ${UBUNTU_IMAGE}
# Asterisk 20, the long-term release that Ubuntu 24.04 maintains, and its hold music.
# tzdata because the image has no time zones and the office opens by Kyiv time.
# It runs as the same user as the integration, because they share files.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends asterisk asterisk-moh-opsound-gsm tzdata \
    && rm -rf /var/lib/apt/lists/* /etc/asterisk/* \
    && groupmod --gid 10001 asterisk \
    && usermod --uid 10001 --gid 10001 asterisk \
    && mkdir -p /etc/asterisk/office /run/officeit /var/spool/officeit/calls /var/spool/officeit/recordings \
    && chown -R 10001:10001 /etc/asterisk /run/officeit /var/spool/officeit /var/lib/asterisk /var/log/asterisk /var/spool/asterisk
COPY --chown=10001:10001 pbx/etc /etc/asterisk
COPY --from=sounds /sounds /usr/share/officeit/sounds
COPY pbx/entrypoint.sh /usr/local/bin/pbx-entrypoint
USER 10001:10001
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s \
    CMD ["asterisk", "-rx", "core waitfullybooted"]
ENTRYPOINT ["pbx-entrypoint"]
