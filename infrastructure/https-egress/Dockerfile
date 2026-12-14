ARG REVIEWED_SQUID=ubuntu/squid:7.2-26.04_stable@sha256:f14c4a3696989d123edda07c75e8fcf3055bd59a25b055f3bd4f40414ec809bf
FROM ${REVIEWED_SQUID}

COPY --chmod=0644 squid.conf /etc/squid/squid.conf
USER 1000:0
ENTRYPOINT ["/usr/sbin/squid-gnutls", "-N", "-f", "/etc/squid/squid.conf"]
CMD []
