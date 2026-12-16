#!/usr/bin/env bash
# Run a built image the way a hosted installation does, against a throwaway PostgreSQL:
# a pre-deploy step that migrates and creates the laboratory once, the web server on $PORT
# answering /ready/, and the scheduled jobs from the same image with PUBLIC_URL and no web
# address of their own. Every value is synthetic and the containers and network are removed.
#
#     tools/ci/image_smoke.sh IMAGE
set -euo pipefail

image="${1:?usage: tools/ci/image_smoke.sh IMAGE}"
run="lab-ops-smoke-$$"
network="$run"
database="$run-db"
web="$run-web"
env_file="$(mktemp)"

cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then docker logs "$web" 2>&1 | tail -n 50 || true; fi
  docker rm -f "$web" "$database" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  rm -f "$env_file"
  exit "$status"
}
trap cleanup EXIT

db_password="$(openssl rand -hex 16)"
docker network create "$network" >/dev/null
docker run --detach --name "$database" --network "$network" \
  -e POSTGRES_USER=lab_ops -e POSTGRES_DB=lab_ops -e POSTGRES_PASSWORD="$db_password" \
  postgres:17 >/dev/null
for _ in $(seq 1 30); do
  if docker exec "$database" pg_isready -U lab_ops -d lab_ops >/dev/null 2>&1; then break; fi
  sleep 2
done
docker exec "$database" pg_isready -U lab_ops -d lab_ops >/dev/null

# Settings shared by the web service and the scheduled jobs. Mail points at a closed port,
# so any attempt to send fails visibly instead of leaving the machine.
cat > "$env_file" <<ENV
DATABASE_URL=postgresql://lab_ops:$db_password@$database:5432/lab_ops
SECRET_KEY=$(openssl rand -hex 32)
DEBUG=false
TIME_ZONE=America/New_York
SOURCE_CODE_URL=https://github.com/openbga/lab-ops
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=127.0.0.1
EMAIL_PORT=1
EMAIL_USE_TLS=true
EMAIL_HOST_USER=smoke
EMAIL_HOST_PASSWORD=smoke
DEFAULT_FROM_EMAIL=noreply@example.invalid
ENV

web_env=(
  --env-file "$env_file"
  -e WEB_CONCURRENCY=1
  -e PORT=10000
  -e RENDER_EXTERNAL_HOSTNAME=ops-smoke.example.test
  -e "LAB_NAME=Example Test Laboratory"
  -e LAB_OWNER_EMAIL=owner@example.test
  -e LAB_OWNER_FIRST_NAME=Test
  -e LAB_OWNER_LAST_NAME=Owner
)

# The pre-deploy command a hosted registration runs before each deployment.
pre_deploy="python manage.py shell -c 'import os, secrets; \
from django.core.management import call_command; \
call_command(\"migrate\", interactive=False); \
from core.models import Lab; \
from accounts.setup import setup_lab; \
Lab.objects.exists() or setup_lab(lab_name=os.environ[\"LAB_NAME\"], username=\"owner\", \
email=os.environ[\"LAB_OWNER_EMAIL\"], password=secrets.token_urlsafe(48), \
first_name=os.environ.get(\"LAB_OWNER_FIRST_NAME\", \"\"), \
last_name=os.environ.get(\"LAB_OWNER_LAST_NAME\", \"\"))'"

echo "Pre-deploy: migrate and create the laboratory"
docker run --rm --network "$network" "${web_env[@]}" "$image" sh -c "$pre_deploy"
echo "Pre-deploy again, as on an upgrade: nothing is recreated"
docker run --rm --network "$network" "${web_env[@]}" "$image" sh -c "$pre_deploy"
docker run --rm --network "$network" "${web_env[@]}" "$image" python manage.py shell -c '
from accounts.models import User
from core.models import Lab
assert Lab.objects.count() == 1, "one laboratory"
owner = User.objects.get(username="owner")
assert owner.email == "owner@example.test" and owner.first_name == "Test", "owner account"
print("Laboratory and owner account present")'

echo "Web server on \$PORT"
docker run --detach --name "$web" --network "$network" -p 127.0.0.1::10000 "${web_env[@]}" \
  "$image" >/dev/null
port="$(docker port "$web" 10000/tcp | head -n 1 | sed 's/.*://')"
ready=""
for _ in $(seq 1 30); do
  if ready="$(curl --fail --silent -H 'Host: ops-smoke.example.test' \
    -H 'X-Forwarded-Proto: https' "http://127.0.0.1:$port/ready/")"; then break; fi
  sleep 2
done
echo "/ready/: $ready"
python3 -c 'import json, sys; assert json.loads(sys.argv[1]) == {"status": "ready"}' "$ready"

echo "Scheduled jobs, as the cron job runs them"
docker run --rm --network "$network" --env-file "$env_file" \
  -e PUBLIC_URL=https://ops-smoke.example.test "$image" python manage.py run_scheduled_jobs
echo "Image smoke test passed"
