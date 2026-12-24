FROM nginxinc/nginx-unprivileged@sha256:a8cb0f33d51fa107c96fd2bd3a71aaf564ec131e9d2bdf8700944f0ed8b170d7
USER root
RUN apk add --no-cache \
    busybox=1.37.0-r35 busybox-binsh=1.37.0-r35 ssl_client=1.37.0-r35 \
    libcrypto3=3.5.10-r0 libssl3=3.5.10-r0 \
    musl=1.2.6-r3 musl-utils=1.2.6-r3 zlib=1.4-r0
COPY nginx.conf /etc/nginx/private-tcp-gateway.conf
USER 101
ENTRYPOINT ["nginx", "-c", "/etc/nginx/private-tcp-gateway.conf", "-g", "daemon off;"]
