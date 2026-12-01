# LifeLink

LifeLink is a Django-based blood bank management system.

## Initial setup

1. Activate the virtual environment and install dependencies:

   ```powershell
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and set `SECRET_KEY` to a generated value, for example:

   ```powershell
   python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
   ```

   For production, keep the key private, set `DEBUG=false`, and configure `ALLOWED_HOSTS` with the deployment hostnames.
3. Use SQLite for local development. For MySQL, set `DB_ENGINE=mysql`, configure `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, and `DB_PORT`, and create the database first. Django 6.1 requires MySQL 8.4+ or MariaDB 10.11+.
4. Apply the existing migrations and run checks:

   ```powershell
   python manage.py migrate
   python manage.py check
   python manage.py test
   ```

The custom `accounts.User` model is configured before the initial migration. Do not migrate with Django's default user model first.

## Donor, patient and hospital access

After signing in as an individual, create a donor profile at `/donors/register/` or a patient profile at `/patients/register/`. Hospital registration is available at `/hospitals/register/`; hospital accounts remain pending until an administrator verifies them. Administrators sign in at `/accounts/login/` and are sent to `/lifelink-admin/`.

Set `GEMINI_API_KEY` to enable the public AI assistant. The rest of the site starts without that optional key.
