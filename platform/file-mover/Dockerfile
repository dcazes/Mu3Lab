# File mover: copies a library to another drive and checks the copy (ctl/drives/libraries.py).
# rsync keeps owners, permissions, hard links, ACLs and extended attributes exactly as they were.
FROM alpine:3.23.8@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2
RUN apk add --no-cache rsync=3.5.2-r1 acl
ENTRYPOINT ["rsync"]
