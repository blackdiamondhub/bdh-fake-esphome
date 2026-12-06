FROM python:3.12-slim

LABEL org.opencontainers.image.source="https://github.com/blackdiamondhub/bdh-fake-esphome" \
      org.opencontainers.image.description="Fake ESPHome native-API device for Black Diamond Hub tests" \
      org.opencontainers.image.licenses="MIT"

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY bdh_fake_esphome ./bdh_fake_esphome
RUN pip install --no-cache-dir . && useradd --uid 10001 --no-create-home fake

USER fake
EXPOSE 6053
# The native API listens on all interfaces inside the container. The control channel stays on the
# container's loopback (reach it with `docker exec`, or share the network namespace in tests).
# FAKE_ESPHOME_TOKEN must be set at run time.
ENTRYPOINT ["python", "-m", "bdh_fake_esphome", "--host", "0.0.0.0"]
