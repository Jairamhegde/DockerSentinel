FROM alpine
CMD rm -f /dev/shm/data; dd if=/dev/zero of=/dev/shm/data bs=1M count=40 2>/dev/null || exit 1; echo "loaded 40 MB"; sleep 3600
