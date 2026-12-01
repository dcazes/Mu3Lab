# immich-go (github.com/simulot/immich-go): imports a Google Photos Takeout into Immich with each
# photo's date, place and albums. Built from its release archive, checked against the release's
# published SHA-256, so the image holds exactly that version.
FROM alpine:3.23.8@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2
ARG TARGETARCH
ARG VERSION=0.32.0
RUN set -eu; \
    case "${TARGETARCH:-amd64}" in \
      amd64) arch=x86_64; sum=6e2ad86bafdadb9466d6515de7cb882726c0aea1a21d51164dff361d7d480a97 ;; \
      arm64) arch=arm64; sum=2c35d9284baae407ef9540bdac5f488971b0bdc7be758a4d7c05ab270af09fdb ;; \
      *) echo "unsupported architecture ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    wget -q -O /tmp/immich-go.tar.gz \
      "https://github.com/simulot/immich-go/releases/download/v${VERSION}/immich-go_Linux_${arch}.tar.gz"; \
    echo "${sum}  /tmp/immich-go.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/immich-go.tar.gz -C /usr/local/bin immich-go; \
    rm /tmp/immich-go.tar.gz; \
    /usr/local/bin/immich-go version
# Runs as Nextcloud's user (www-data, 33) so it can read the export from the person's files.
USER 33:33
ENTRYPOINT ["/usr/local/bin/immich-go"]
