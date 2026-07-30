"""Настройки для прогона тестов.

Отдельный модуль нужен по двум причинам:
  * .env указывает на postgres из docker-compose (host "db"), недоступный локально;
  * штатный PBKDF2-хешер съедал основную часть времени прогона — в тестах
    создаются сотни пользователей.

Запуск: python manage.py test --settings=core.settings_test
"""
from .settings import *  # noqa: F401,F403

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}

PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']

EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'

STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}

CELERY_TASK_ALWAYS_EAGER = True

LOGGING['loggers']['django']['handlers'] = ['console']  # noqa: F405

DEBUG = False
