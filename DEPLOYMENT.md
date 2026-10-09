# Deployment With Docker Compose

## 1. Prepare Env

Copy the Docker env example:

```bash
cp .env.docker.example .env
```

Edit `.env` and set at least:

```env
SECRET_KEY=change-me-to-a-long-random-secret
DEBUG=False
ALLOWED_HOSTS=your-domain.com,localhost,127.0.0.1
CSRF_TRUSTED_ORIGINS=https://your-domain.com
CORS_ALLOWED_ORIGINS=https://your-frontend-domain.com
POSTGRES_PASSWORD=change-me-db-password
DB_PASSWORD=change-me-db-password
```

For local Docker testing, these are fine:

```env
ALLOWED_HOSTS=localhost,127.0.0.1
CSRF_TRUSTED_ORIGINS=http://localhost:8000
CORS_ALLOWED_ORIGINS=http://localhost:3000
```

## 2. Build And Start

```bash
docker compose up -d --build
```

The web container automatically runs:

```bash
python manage.py migrate --noinput
python manage.py collectstatic --noinput
```
 
Adminer will be available behind Nginx at:

```text
https://kampaoptom.kg/adminer/
```

Default HTTP Basic Auth credentials:

```text
Username: adminer
Password: change-me-adminer-password
```

Change this before production by editing:

```text
deploy/nginx/adminer.htpasswd
```

Current file format:

```text
username:{SHA}base64_of_sha1_password
```

Default PostgreSQL connection values inside Adminer:

```text
System: PostgreSQL
Server: db
Username: value of POSTGRES_USER
Password: value of POSTGRES_PASSWORD
Database: value of POSTGRES_DB
```

## 3. Create Admin User

```bash
docker compose exec web python manage.py createsuperuser
```

## 4. Logs

```bash
docker compose logs -f web
docker compose logs -f db
```

## 5. Stop

```bash
docker compose down
```

To stop and remove database/static/media volumes:

```bash
docker compose down -v
```

Use `down -v` carefully because it deletes PostgreSQL data.

## Services

`web` runs Django with Gunicorn on port `${APP_PORT:-8000}`.

`db` runs PostgreSQL 16 with a persistent `postgres_data` volume.

`adminer` provides a lightweight web UI for PostgreSQL and is exposed only through Nginx at `/adminer/` with Basic Auth.

Static, media, and logs are persisted in Docker volumes:

```text
static_data
media_data
logs_data
```

## Production Notes

Put Nginx or another reverse proxy in front of `web` for HTTPS.

Set `DEBUG=False` in production.

Set real `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, and `CORS_ALLOWED_ORIGINS`.

Back up the `postgres_data` volume or PostgreSQL database regularly.
