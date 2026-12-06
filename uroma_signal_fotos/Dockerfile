# Fest eingetragen (nicht BUILD_FROM): Home Assistant gibt sonst sein Alpine-Basis-Image vor
FROM docker.io/library/eclipse-temurin:25-jre-noble

# signal-cli (Java) + libsignal für die jeweilige Architektur.
# signal-cli bringt libsignal nur für x86_64 mit – für den Raspberry Pi (aarch64) kommt sie aus
# bbernhard/libsignal-client-builds (wie im verbreiteten signal-cli-rest-api). Beide Downloads sind
# über ihre Prüfsumme festgenagelt: andere Dateien bricht der Bau ab.
ARG SIGNAL_CLI_VERSION=0.14.10
ARG SIGNAL_CLI_SHA256=706a57d9faae7525cf732936efdabf210146e3c83f9e8ae7e4e62f5946121c33
ARG LIBSIGNAL_VERSION=0.106.1
ARG LIBSIGNAL_SHA256=a4f7f4c83bb48d90e920c390f78af9131092317ec703f21cd3d812327a75f42f

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pil python3-qrcode zip curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    cd /tmp; \
    curl -fsSL -o signal-cli.tar.gz "https://github.com/AsamK/signal-cli/releases/download/v${SIGNAL_CLI_VERSION}/signal-cli-${SIGNAL_CLI_VERSION}.tar.gz"; \
    echo "${SIGNAL_CLI_SHA256}  signal-cli.tar.gz" | sha256sum -c -; \
    tar xzf signal-cli.tar.gz -C /opt; \
    ln -s "/opt/signal-cli-${SIGNAL_CLI_VERSION}/bin/signal-cli" /usr/local/bin/signal-cli; \
    curl -fsSL -o libsignal.tar.gz "https://github.com/bbernhard/libsignal-client-builds/releases/download/v${LIBSIGNAL_VERSION}/libsignal-client-build-v${LIBSIGNAL_VERSION}.tar.gz"; \
    echo "${LIBSIGNAL_SHA256}  libsignal.tar.gz" | sha256sum -c -; \
    tar xzf libsignal.tar.gz; \
    case "$(uname -m)" in \
        aarch64) cp arm64/libsignal_jni.so libsignal_jni.so ;; \
        x86_64) cp x86-64/libsignal_jni.so libsignal_jni.so ;; \
        *) echo "Unbekannte Architektur $(uname -m)"; exit 1 ;; \
    esac; \
    zip -qu "/opt/signal-cli-${SIGNAL_CLI_VERSION}/lib/libsignal-client-${LIBSIGNAL_VERSION}.jar" libsignal_jni.so; \
    rm -rf /tmp/*; \
    signal-cli --version

COPY signal_fotos.py /app/signal_fotos.py

ENV PYTHONUNBUFFERED=1
CMD ["python3", "/app/signal_fotos.py"]
