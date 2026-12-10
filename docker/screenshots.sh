#!/bin/sh
set -eu

project="pgeye-screenshots-$$"
compose() {
    docker compose -p "$project" -f docker-compose.yml -f docker-compose.test.yml \
        -f docker-compose.screenshots.yml "$@"
}
trap 'compose down --volumes --remove-orphans' EXIT
trap 'exit 1' INT TERM

uv run --locked --only-group screenshots python tools/screenshots.py --install-browser
compose build backend
compose up -d --wait backend
PGEYE_DEMO_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
export PGEYE_DEMO_PASSWORD
compose exec -T -e PGEYE_DEMO_PASSWORD backend python manage.py seed_demo >/dev/null
uv run --locked --only-group screenshots python tools/screenshots.py "http://$(compose port backend 8000)"
