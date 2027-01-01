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
backend() {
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
    .venv/bin/python backend/manage.py migrate --noinput
    .venv/bin/python backend/manage.py sync_feature_registry
    exec .venv/bin/python backend/manage.py runserver 127.0.0.1:8000 --noreload
}

backend &
django_pid=$!
vite_pid=""
trap 'kill "$django_pid" ${vite_pid:+"$vite_pid"} 2>/dev/null || true' EXIT
trap 'exit 130' INT TERM
(cd frontend && exec node_modules/.bin/vite --mode local-https) &
vite_pid=$!
wait -n "$django_pid" "$vite_pid"
