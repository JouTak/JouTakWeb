#!/usr/bin/env bash
# Local HTTPS for the SPA, Django and the Nextcloud callback.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
state="$PWD/.local-https"
origin=https://joutak.localhost:5173
mkdir -p "$state"
chmod 700 "$state"

if [[ ! -s "$state/server.key" || ! -s "$state/server.crt" ]] ||
   ! openssl x509 -in "$state/server.crt" -checkend 86400 -noout >/dev/null; then
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
        -nodes -days 90 -subj '/CN=joutak.localhost' \
        -addext 'subjectAltName=DNS:joutak.localhost' \
        -addext 'basicConstraints=critical,CA:FALSE' \
        -addext 'keyUsage=critical,digitalSignature' \
        -addext 'extendedKeyUsage=serverAuth' \
        -keyout "$state/server.key" -out "$state/server.crt"
fi

if [[ ${1:-} == browser ]]; then
    # Chromium on Linux reads NSS from HOME even with --user-data-dir.
    if [[ -z ${XAUTHORITY:-} && -f "$HOME/.Xauthority" ]]; then
        export XAUTHORITY="$HOME/.Xauthority"
    fi
    export HOME="$state/home"
    export XDG_DATA_HOME="$HOME/.local/share" XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="$HOME/.cache"
    export PATH="$state/bin:$PATH"
    command -v certutil >/dev/null || { echo "Install libnss3-tools first." >&2; exit 1; }
    for db in "$HOME/.pki/nssdb" "$XDG_DATA_HOME/pki/nssdb"; do
        mkdir -p "$db"
        if [[ ! -f "$db/cert9.db" ]]; then
            certutil -N -d "sql:$db" --empty-password
        fi
        if certutil -L -d "sql:$db" -n JouTakLocal >/dev/null 2>&1; then
            certutil -D -d "sql:$db" -n JouTakLocal
        fi
        certutil -A -d "sql:$db" -n JouTakLocal -t 'P,,' -i "$state/server.crt"
    done
    for browser in "${JOUTAK_BROWSER:-}" chromium google-chrome /opt/yandex/browser/yandex_browser; do
        if [[ -n "$browser" ]] && command -v "$browser" >/dev/null; then
            exec "$browser" --user-data-dir="$state/profile" --no-first-run --no-default-browser-check "$origin/login?next=%2Faccount%2Fsecurity"
        fi
    done
    echo "Set JOUTAK_BROWSER to a Chromium executable." >&2
    exit 1
fi

# Keep Django credentials and the development database out of the SPA.
configure_backend() {
    unset DATABASE_URL_FILE DJANGO_SECRET_KEY_FILE
    export DJANGO_SETTINGS_MODULE=backend.settings.dev JOUTAK_LOCAL_HTTPS=true
    export DATABASE_URL="sqlite:///$state/dev.sqlite3" MEDIA_ROOT="$state/media"
    export DJANGO_ALLOWED_HOSTS=joutak.localhost DJANGO_API_HOSTS=joutak.localhost
    export FRONTEND_BASE_URL="$origin" DJANGO_CSRF_TRUSTED_ORIGINS="$origin"
    export CORS_ALLOW_ALL_ORIGINS=false
    export WEBAUTHN_ACCOUNT_ORIGINS="$origin"
    export WEBAUTHN_ADMIN_ORIGINS=https://admin.localhost
    export WEBAUTHN_ALLOWED_ORIGINS="$origin,https://admin.localhost"
    export NEXTCLOUD_REDIRECT_URI="$origin/accounts/oidc/nextcloud/login/callback/"
    if [[ ! -s "$state/django.secret" ]]; then
        openssl rand -hex 48 > "$state/django.secret"
    fi
    export DJANGO_SECRET_KEY="$(<"$state/django.secret")"
    if [[ ! -s "$state/fernet.key" ]]; then
        .venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())' > "$state/fernet.key"
    fi
    export INTEGRATIONS_ENCRYPTION_KEY_FILE="$state/fernet.key"
    if [[ -s "$state/nextcloud.id" && -s "$state/nextcloud.secret" ]]; then
        export NEXTCLOUD_CLIENT_ID="$(<"$state/nextcloud.id")"
        export NEXTCLOUD_CLIENT_SECRET_FILE="$state/nextcloud.secret"
        export NEXTCLOUD_LINK_ENABLED="${NEXTCLOUD_LINK_ENABLED:-true}"
    fi
}

backend() {
    configure_backend
    .venv/bin/python backend/manage.py migrate --noinput
    .venv/bin/python backend/manage.py sync_feature_registry
    exec .venv/bin/python backend/manage.py runserver 127.0.0.1:8000 --noreload
}

if [[ ${1:-} == worker || ${1:-} == worker-check ]]; then
    configure_backend
    export Q_CLUSTER_NAME=integrations
    export JOUTAK_Q_REDIS_SOCKET="$state/redis/redis.sock"
    if [[ $1 == worker-check ]]; then
        exec .venv/bin/python backend/manage.py check_integration_worker --live
    fi
    .venv/bin/python backend/manage.py migrate --check
    mkdir -p "$state/redis"
    # Private socket only. No network, host ports or credentials in Docker.
    redis_id=$(docker run -d --rm --name "joutak-integrations-$(id -u)" \
        --network none --user "$(id -u):$(id -g)" \
        --mount "type=bind,src=$state/redis,dst=/run/joutak" \
        redis:7-alpine redis-server --port 0 --save "" --appendonly no \
        --unixsocket /run/joutak/redis.sock --unixsocketperm 700)
    worker_pid=""
    cleanup_worker() {
        if [[ -n "$worker_pid" ]]; then
            kill -TERM "$worker_pid" 2>/dev/null || true
            wait "$worker_pid" || true
        fi
        docker stop "$redis_id" >/dev/null || true
    }
    trap cleanup_worker EXIT
    trap 'exit 130' INT TERM
    for _ in {1..50}; do
        if [[ -S "$JOUTAK_Q_REDIS_SOCKET" ]]; then break; fi
        sleep 0.1
    done
    [[ -S "$JOUTAK_Q_REDIS_SOCKET" ]] || { echo "Redis socket unavailable" >&2; exit 1; }
    .venv/bin/python backend/manage.py qcluster &
    worker_pid=$!
    wait "$worker_pid"
    exit
fi

backend &
django_pid=$!
vite_pid=""
trap 'kill "$django_pid" ${vite_pid:+"$vite_pid"} 2>/dev/null || true' EXIT
trap 'exit 130' INT TERM
(cd frontend && exec node_modules/.bin/vite --mode local-https) &
vite_pid=$!
wait -n "$django_pid" "$vite_pid"
