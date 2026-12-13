FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update \
 && apt-get install --yes --no-install-recommends nftables \
 && dpkg-query -W -f='${Package}=${Version}\n' > /usr/local/share/network-control.packages \
 && rm -rf /var/lib/apt/lists/*
ENTRYPOINT ["nft"]
