"""
URL configuration for МойСклад project.
"""
from django.contrib import admin
from django.urls import path, include, re_path
from django.conf import settings
from django.conf.urls.static import static
from django.views.static import serve
from rest_framework import permissions
from drf_yasg.views import get_schema_view
from drf_yasg import openapi

# Swagger documentation setup
schema_view = get_schema_view(
    openapi.Info(
        title="МойСклад API",
        default_version='v1',
        description="API документация для системы учета МойСклад",
        terms_of_service="https://www.moysklad.com/terms/",
        contact=openapi.Contact(email="support@moysklad.com"),
        license=openapi.License(name="MIT License"),
    ),
    public=True,
    permission_classes=(permissions.AllowAny,),
)

urlpatterns = [
    # Admin
    path('admin/', admin.site.urls),

    # API Documentation
    path('swagger/', schema_view.with_ui('swagger', cache_timeout=0), name='schema-swagger-ui'),
    path('redoc/', schema_view.with_ui('redoc', cache_timeout=0), name='schema-redoc'),

    # API v1
    path('api/v1/auth/', include('djoser.urls')),
    path('api/v1/auth/', include('djoser.urls.jwt')),
    path('api/v1/', include('api_v1.urls')),
]

# Загруженные файлы (фото товаров) раздаём всегда, а не только при DEBUG.
# Иначе при DEBUG=False они отдают 404 везде, где перед gunicorn нет nginx —
# ровно как это было со статикой админки. Статику отдаёт whitenoise.
# Через serve напрямую: хелпер static() при DEBUG=False молча возвращает пустой
# список, и раздачи не появляется вовсе.
urlpatterns += [
    re_path(
        r'^media/(?P<path>.*)$',
        serve,
        {'document_root': settings.MEDIA_ROOT},
    ),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
