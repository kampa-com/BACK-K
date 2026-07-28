from django.conf import settings
from django.db import models


class SystemErrorLog(models.Model):
    """Неотловленная ошибка сервера (500).

    Пишется middleware при любом необработанном исключении, а владелец сервиса
    видит их в панели «Ошибки системы» и помечает разобранные как решённые.
    """

    LEVEL_CHOICES = [
        ('info', 'Инфо'),
        ('warning', 'Предупреждение'),
        ('error', 'Ошибка'),
        ('critical', 'Критично'),
    ]

    # Компания, в контексте которой упал запрос. Пусто — если ошибка случилась
    # у super_admin или на анонимном запросе (ему компания не принадлежит).
    company = models.ForeignKey(
        'companies.Company',
        on_delete=models.CASCADE,
        related_name='error_logs',
        null=True,
        blank=True,
        verbose_name='Компания',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='error_logs',
        null=True,
        blank=True,
        verbose_name='Пользователь',
    )

    level = models.CharField('Уровень', max_length=20, choices=LEVEL_CHOICES, default='error')
    endpoint = models.CharField('Эндпоинт', max_length=500, blank=True)
    method = models.CharField('HTTP-метод', max_length=10, blank=True)
    module = models.CharField('Модуль', max_length=255, blank=True)
    message = models.TextField('Сообщение', blank=True)
    traceback = models.TextField('Трейсбек', blank=True)

    request_payload = models.TextField('Тело запроса', blank=True)
    ip_address = models.GenericIPAddressField('IP-адрес', null=True, blank=True)
    user_agent = models.TextField('User-Agent', blank=True)

    is_resolved = models.BooleanField('Решена', default=False)
    resolution_note = models.TextField('Как решена', blank=True)
    resolved_at = models.DateTimeField('Дата решения', null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='resolved_error_logs',
        null=True,
        blank=True,
        verbose_name='Решил',
    )

    created_at = models.DateTimeField('Дата', auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = 'Ошибка системы'
        verbose_name_plural = 'Ошибки системы'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['company', 'is_resolved']),
            models.Index(fields=['level', 'is_resolved']),
        ]

    def __str__(self):
        return f'{self.get_level_display()}: {self.message[:60]}'
