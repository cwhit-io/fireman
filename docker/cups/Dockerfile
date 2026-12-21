# syntax=docker/dockerfile:1
FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive

# Install CUPS print server + PDF-to-PostScript filter chain for the Fiery PPD.
# Debian bookworm keeps poppler-utils and cups-filters on stable releases,
# avoiding rolling-release pdftops filter regressions (see docs/printing_incident.md).
RUN apt-get update && apt-get install -y --no-install-recommends \
    cups \
    cups-client \
    cups-bsd \
    cups-filters \
    poppler-utils \
    ghostscript \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install the Konica Minolta / Fiery IC-419 PPD from additional build context `ppd`
COPY --from=ppd EF604620.PPD /usr/share/cups/model/EF604620.PPD
COPY cupsd.conf /etc/cups/cupsd.conf
COPY entrypoint.sh /usr/local/bin/cups-entrypoint.sh

RUN chmod 0644 /etc/cups/cupsd.conf /usr/share/cups/model/EF604620.PPD \
    && chmod 0755 /usr/local/bin/cups-entrypoint.sh \
    && mkdir -p /run/cups /var/spool/cups /var/cache/cups

# Internal Docker network only — never publish port 631 to the host.
EXPOSE 631

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD lpstat -p "${CUPS_QUEUE_NAME:-fiery_hold}" | grep -qiE "idle|printing" || exit 1

ENTRYPOINT ["/usr/local/bin/cups-entrypoint.sh"]
