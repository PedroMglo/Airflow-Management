# Disposable native-provider/integration tools; never a production runtime.
ARG PLATFORM_IMAGE
FROM ${PLATFORM_IMAGE}
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-17 openssl \
 && mkdir -p /opt/acceptance \
 && dpkg-query -W > /opt/acceptance/dpkg-manifest.txt \
 && rm -rf /var/lib/apt/lists/*
ENV PATH=/usr/lib/postgresql/17/bin:${PATH}
USER 1000:0
