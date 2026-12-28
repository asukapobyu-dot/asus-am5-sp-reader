FROM python:3.12-slim

LABEL org.opencontainers.image.title="ASUS AM5 SP Score & V/F Prediction Reader" \
      org.opencontainers.image.description="Zero-mod, read-only ASUS AM5 desktop SP score & V/F prediction reader, BIOS compatibility checker & cross-platform AM5 estimator" \
      org.opencontainers.image.source="https://github.com/asukapobyu-dot/asus-am5-sp-reader" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8

WORKDIR /app
COPY sp_engine.py bios_checker.py read_asusai.py LICENSE README.md ./

# No default CMD so mounting /sys/firmware/efi/efivars works with zero extra arguments;
# pass --help, --manual, --manual-cores, --from-hex, or --check-bios as needed.
ENTRYPOINT ["python3", "/app/read_asusai.py"]
