#!/usr/bin/env bash
# Обновление боевого сервера: git pull -> бэкап БД -> пересборка -> проверка.
#
# Запуск на сервере:
#   cd /opt/kampa/back-k && bash deploy/update-server.sh
#
# Токен GitHub (только чтение репозитория достаточно) берётся из:
#   1) переменной окружения GITHUB_TOKEN;
#   2) файла /opt/kampa/.github_token (chmod 600);
#   3) интерактивного ввода.
# В git remote и в историю команд токен не попадает.
#
# Переопределяемые переменные: APP_DIR, BRANCH, GITHUB_USER, TOKEN_FILE, SITE_URL.
# Тело скрипта обёрнуто в функцию: bash должен прочитать его целиком до запуска. Иначе git pull
# внутри скрипта подменил бы сам файл, пока он исполняется, и поведение стало бы непредсказуемым.
main() {
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/kampa/back-k}"
BRANCH="${BRANCH:-nur}"
GITHUB_USER="${GITHUB_USER:-Iskanov-Nurdan}"
TOKEN_FILE="${TOKEN_FILE:-/opt/kampa/.github_token}"
SITE_URL="${SITE_URL:-https://pos.bsc.kg}"
BACKUP_DIR="${BACKUP_DIR:-$APP_DIR/backups}"

log() { printf '\n==> %s\n' "$*"; }
die() { printf '\nОШИБКА: %s\n' "$*" >&2; exit 1; }

cd "$APP_DIR" || die "нет каталога $APP_DIR"
[ -f docker-compose.yml ] || die "в $APP_DIR нет docker-compose.yml"

# --- токен ----------------------------------------------------------------
TOKEN="${GITHUB_TOKEN:-}"
if [ -z "$TOKEN" ] && [ -f "$TOKEN_FILE" ]; then
  TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"
fi
if [ -z "$TOKEN" ]; then
  read -rsp "GitHub токен для $GITHUB_USER: " TOKEN; echo
fi
[ -n "$TOKEN" ] || die "токен не задан"
AUTH="$(printf '%s:%s' "$GITHUB_USER" "$TOKEN" | base64 -w0)"
git_auth() { git -c "http.extraHeader=Authorization: Basic $AUTH" "$@"; }

# --- рабочая копия --------------------------------------------------------
# Фронт заливают с ноутбука через scp (deploy-front.ps1), и это источник правды: в репозитории
# лежит устаревшая сборка. Раньше скрипт откатывал frontend/ к версии из git, и после каждого
# обновления на сайте оказывался СТАРЫЙ фронт. Теперь заливку запоминаем и возвращаем после pull.
FRONT_BACKUP="$(mktemp -d)"
trap 'rm -rf "$FRONT_BACKUP"' EXIT
if [ -d frontend ] && [ -n "$(ls -A frontend 2>/dev/null)" ]; then
  cp -a frontend/. "$FRONT_BACKUP/"
  HAVE_FRONT_BACKUP=1
else
  HAVE_FRONT_BACKUP=0
fi

# Чтобы pull не споткнулся о «локальные правки» в отслеживаемых файлах frontend/, на время
# обновления сбрасываем их к версии из git (залитая сборка уже сохранена выше).
log "Сохраняю залитый фронт и сбрасываю frontend/ на время обновления"
git checkout -- frontend 2>/dev/null || true
git clean -fdq frontend 2>/dev/null || true

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  git status --short
  die "в рабочей копии есть чужие правки — разберитесь с ними вручную (git status / git diff)"
fi

# --- бэкап БД -------------------------------------------------------------
log "Бэкап базы данных"
mkdir -p "$BACKUP_DIR"
BACKUP_FILE="$BACKUP_DIR/kampa_$(date +%Y%m%d_%H%M%S).sql.gz"
if docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip > "$BACKUP_FILE" \
   && [ -s "$BACKUP_FILE" ]; then
  echo "Сохранён: $BACKUP_FILE"
  # Хранить только 10 последних бэкапов.
  ls -1t "$BACKUP_DIR"/kampa_*.sql.gz 2>/dev/null | tail -n +11 | xargs -r rm -f
else
  rm -f "$BACKUP_FILE"
  die "бэкап не удался (контейнер db запущен?). Обновление остановлено."
fi

# --- код ------------------------------------------------------------------
log "Получаю код: ветка $BRANCH"
PREV="$(git rev-parse --short HEAD)"
git_auth fetch origin "$BRANCH"
git checkout "$BRANCH"
git_auth pull --ff-only origin "$BRANCH"
NEW="$(git rev-parse --short HEAD)"
echo "Было: $PREV  ->  стало: $NEW"

# Возвращаем залитый через scp фронт поверх версии из git.
if [ "$HAVE_FRONT_BACKUP" = "1" ]; then
  log "Возвращаю залитый фронт"
  mkdir -p frontend
  find frontend -mindepth 1 -delete
  cp -a "$FRONT_BACKUP"/. frontend/
  chmod -R a+rX frontend
fi

# --- сборка и запуск ------------------------------------------------------
log "Пересборка и запуск контейнеров"
docker compose up -d --build
# nginx запоминает адрес web при старте. После пересборки у web новый IP, и без
# перезапуска nginx отвечает 502 Bad Gateway на любой запрос к API.
docker compose restart nginx

log "Жду, пока web стабильно запустится"
ok=0
for i in $(seq 1 30); do
  state="$(docker compose ps --format '{{.State}}' web 2>/dev/null | head -n1 || true)"
  if [ "$state" = "running" ]; then
    # Контейнер в цикле перезапуска иногда на секунду бывает running — проверяем дважды.
    sleep 5
    state2="$(docker compose ps --format '{{.State}}' web 2>/dev/null | head -n1 || true)"
    if [ "$state2" = "running" ]; then ok=1; break; fi
  fi
  sleep 4
done

log "Последние строки лога web"
docker compose logs --tail=25 web

if [ "$ok" -ne 1 ]; then
  die "web не поднялся. Откат: git checkout $PREV && docker compose up -d --build ; бэкап: $BACKUP_FILE"
fi

log "Проверка сайта"
code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$SITE_URL/" || true)"
api="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "$SITE_URL/api/v1/" || true)"
echo "$SITE_URL/        -> $code (ждём 200)"
echo "$SITE_URL/api/v1/ -> $api (ждём 401: API жив, нужна авторизация)"
echo "Фронт: $(curl -s --max-time 15 "$SITE_URL/" | grep -o 'index-[A-Za-z0-9_-]*\.js' | head -n1)"

log "Готово. Если браузер показывает старую версию — Ctrl+Shift+R."
}

main "$@"
