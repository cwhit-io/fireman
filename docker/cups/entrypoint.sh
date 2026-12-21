#!/usr/bin/env sh
set -eu

QUEUE_NAME="${CUPS_QUEUE_NAME:-fiery_hold}"
FIERY_IP="${FIERY_IP:-10.10.96.103}"
PRINTER_URI="${FIERY_LPD_URI:-lpd://${FIERY_IP}/hold}"
PPD_PATH="/usr/share/cups/model/EF604620.PPD"

mkdir -p /run/cups /var/spool/cups /var/cache/cups

# Start cupsd in foreground mode in a background subshell so we can register
# queues once the Unix socket is ready and cleanly forward signals.
/usr/sbin/cupsd -f &
CUPS_PID=$!

cleanup() {
    kill -TERM "${CUPS_PID}" 2>/dev/null || true
    wait "${CUPS_PID}" 2>/dev/null || true
}
trap cleanup TERM INT

i=0
while [ ! -S /run/cups/cups.sock ]; do
    i=$((i + 1))
    if [ "${i}" -ge 30 ]; then
        echo "ERROR: cupsd did not create /run/cups/cups.sock in time" >&2
        cleanup
        exit 1
    fi
    sleep 0.5
done

# Register the Fiery hold queue with the full Fiery PPD (not raw) so CUPS
# applies all EF* PPD options and PageSize before sending to Fiery LPD.
lpadmin -p "${QUEUE_NAME}" -E \
    -v "${PRINTER_URI}" \
    -P "${PPD_PATH}" \
    -o printer-error-policy=retry-job \
    -o printer-is-shared=true

cupsenable "${QUEUE_NAME}"
cupsaccept "${QUEUE_NAME}"

echo "CUPS ready:"
lpstat -v "${QUEUE_NAME}"
lpstat -p "${QUEUE_NAME}"

wait "${CUPS_PID}"
