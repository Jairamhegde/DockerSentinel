FROM alpine
CMD if [ -z "$DATABASE_URL" ]; then echo "Error: environment variable DATABASE_URL is not set"; exit 1; fi; echo "connected"; sleep 3600
