ARG REVIEWED_SQUID
FROM ${REVIEWED_SQUID}

COPY --chmod=0644 squid.conf /etc/squid/squid.conf
USER 1000:0
ENTRYPOINT ["/usr/sbin/squid-gnutls", "-N", "-f", "/etc/squid/squid.conf"]
CMD []
