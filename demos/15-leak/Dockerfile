FROM alpine
CMD i=0; while [ $i -lt 28 ]; do dd if=/dev/zero of=/dev/shm/leak$i bs=1M count=2 2>/dev/null; i=$((i+1)); sleep 1; done; sleep 3600
