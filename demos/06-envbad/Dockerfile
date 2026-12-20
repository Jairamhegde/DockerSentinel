FROM alpine
ENV PORT=abc
CMD case "$PORT" in ''|*[!0-9]*) echo "invalid value for environment variable PORT"; exit 1;; esac; echo "listening"; sleep 3600
