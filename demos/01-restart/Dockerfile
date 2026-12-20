FROM alpine
CMD if [ ! -f /tmp/started ]; then touch /tmp/started; echo "db:5432 connect: connection refused"; exit 1; fi; echo "app running"; sleep 3600
